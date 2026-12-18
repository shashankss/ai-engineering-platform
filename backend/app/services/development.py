"""Development stage use cases (stages 8-11): pick a ready task, its workspace and tool access, the pull
request, and CI results.

CI results arrive two ways and are applied idempotently: GitHub webhooks (`check_suite`, `check_run`,
`workflow_run`, `status`, `pull_request`) and a poller for open PRs whose CI is still pending (missed
webhooks, or local setups GitHub cannot reach). Either way `apply_ci` records a test run once per head SHA
and re-queues the workflow run waiting for that PR.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import timedelta
from typing import Any

import structlog
from aiep_contracts.development import TaskBrief, ToolAccess
from aiep_contracts.tooltoken import ToolTokenClaims, mint
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.domain.enums import (
    CIStatus,
    PullRequestState,
    TaskKind,
    TaskStatus,
    TestRunSource,
    TestRunStatus,
    WorkflowStatus,
    WorkspaceStatus,
)
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.github.port import CIResult, GitHubError, PullInfo, SourceControl
from app.persistence.base import utcnow
from app.persistence.models import (
    GitHubRepository,
    Project,
    PullRequest,
    Task,
    TaskDependency,
    TestRun,
    WorkflowRun,
    Workspace,
)

log = structlog.get_logger(__name__)
PLAN_REF = re.compile(r"Plan ref:\s*([A-Za-z0-9.\-]+)")
AC_LINE = re.compile(r"Acceptance criteria:\s*(.+)")
READY = (TaskStatus.NEW, TaskStatus.READY)
_PRIORITY = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


def _slug(text: str, limit: int) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-") or "x"


def plan_ref(task: Task) -> str:
    m = PLAN_REF.search(task.description or "")
    return m.group(1) if m else ""


def branch_prefix(project: Project) -> str:
    return f"ai/{_slug(project.slug, 40)}/"


def task_branch(project: Project, task: Task) -> str:
    ref = plan_ref(task)
    label = _slug(f"{ref} {task.title}" if ref else task.title, 40)
    return f"{branch_prefix(project)}{label}-{task.id.hex[:6]}"


def workspace_key(project: Project, task: Task) -> str:
    return f"{_slug(project.slug, 24)}-{task.id.hex[:12]}"


# --------------------------------------------------------------------------- task selection


async def next_ready_task(s: AsyncSession, project_id: uuid.UUID, skip: set[str]) -> Task | None:
    """The next implementable task: kind task, not started, every dependency done. Highest priority first."""
    tasks = (
        await s.scalars(
            select(Task).where(
                Task.project_id == project_id, Task.kind == TaskKind.TASK, Task.status.in_(READY)
            )
        )
    ).all()
    if not tasks:
        return None
    deps = (
        await s.execute(
            select(TaskDependency.task_id, Task.status)
            .join(Task, Task.id == TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id.in_([t.id for t in tasks]))
        )
    ).all()
    blocked = {task_id for task_id, status in deps if status != TaskStatus.DONE}
    ready = [t for t in tasks if t.id not in blocked and str(t.id) not in skip]
    ready.sort(key=lambda t: (_PRIORITY.get(t.priority.value, 2), t.created_at, t.id))
    return ready[0] if ready else None


async def task_brief(s: AsyncSession, task: Task, srs: dict[str, Any] | None) -> TaskBrief:
    """What the agent needs to know about the task, with the parent story's acceptance criteria resolved from
    the SRS (plan stories reference SRS acceptance-criteria ids)."""
    text = task.description or ""
    ids: list[str] = []
    for item in (task, await s.get(Task, task.parent_id) if task.parent_id else None):
        if item is not None:
            m = AC_LINE.search(item.description or "")
            if m:
                ids += [x.strip() for x in m.group(1).split(",") if x.strip()]
    by_id = {a.get("id"): a for a in (srs or {}).get("acceptance_criteria") or []}
    criteria = []
    for ac_id in dict.fromkeys(ids):
        a = by_id.get(ac_id)
        criteria.append(f"{ac_id}: Given {a['given']}, when {a['when']}, then {a['then']}" if a else ac_id)
    return TaskBrief(
        task_id=str(task.id),
        ref=plan_ref(task),
        title=task.title,
        description=text[:20_000],
        acceptance_criteria=criteria[:50],
    )


async def roll_up_done(s: AsyncSession, task: Task, actor: Principal) -> int:
    """Mark parents (story, epic) done once all their children are done. Returns how many were closed."""
    from app.services import tasks as task_svc

    closed = 0
    parent_id = task.parent_id
    while parent_id is not None:
        parent = await s.get(Task, parent_id, with_for_update=True)
        if parent is None or parent.status == TaskStatus.DONE:
            break
        children = (await s.scalars(select(Task.status).where(Task.parent_id == parent.id))).all()
        if any(st not in (TaskStatus.DONE, TaskStatus.CANCELLED) for st in children):
            break
        await task_svc.update_task(s, actor, parent, expected_version=None, status=TaskStatus.DONE)
        closed += 1
        parent_id = parent.parent_id
    return closed


# --------------------------------------------------------------------------- workspace and tool access


async def ensure_workspace(
    s: AsyncSession, project: Project, task: Task, repo: GitHubRepository
) -> Workspace:
    key = workspace_key(project, task)
    ws = await s.scalar(select(Workspace).where(Workspace.key == key))
    if ws is None:
        ws = Workspace(
            project_id=project.id,
            task_id=task.id,
            key=key,
            repo_full_name=repo.full_name,
            branch=task_branch(project, task),
            base_branch=repo.default_branch,
        )
        s.add(ws)
        await s.flush()
        record_event(
            s,
            event_type="workspace.created",
            actor=SYSTEM,
            entity_type="workspace",
            entity_id=ws.id,
            project_id=project.id,
            data={"key": key, "repo": repo.full_name, "branch": ws.branch, "task_id": str(task.id)},
        )
    ws.status = WorkspaceStatus.ACTIVE
    ws.destroyed_at = None
    return ws


def tool_access(
    settings: Settings, project: Project, ws: Workspace, execution_id: uuid.UUID, agent: str
) -> ToolAccess:
    """Mint the per-execution MCP token: bound to this workspace, repo, branch and execution; expires."""
    claims = ToolTokenClaims(
        workspace_id=ws.key,
        project_id=str(project.id),
        execution_id=str(execution_id),
        agent=agent,
        repo=ws.repo_full_name,
        branch=ws.branch,
        base_branch=ws.base_branch,
        branch_prefix=branch_prefix(project),
        exp=int(time.time()) + settings.tool_token_ttl_seconds,
    )
    return ToolAccess(
        mcp_url=settings.mcp_public_url,
        token=mint(settings.mcp_token_secret.get_secret_value(), claims),
        workspace_id=ws.key,
        repo=ws.repo_full_name,
        branch=ws.branch,
        base_branch=ws.base_branch,
    )


async def mark_destroyed(s: AsyncSession, key: str) -> None:
    ws = await s.scalar(select(Workspace).where(Workspace.key == key))
    if ws is not None and ws.status != WorkspaceStatus.DESTROYED:
        ws.status = WorkspaceStatus.DESTROYED
        ws.destroyed_at = utcnow()
        record_event(
            s,
            event_type="workspace.destroyed",
            actor=SYSTEM,
            entity_type="workspace",
            entity_id=ws.id,
            project_id=ws.project_id,
            data={"key": key},
        )


# --------------------------------------------------------------------------- pull requests


async def record_pull_request(
    s: AsyncSession,
    repo: GitHubRepository,
    task_id: uuid.UUID,
    pr: PullInfo,
    actor: Principal,
) -> PullRequest:
    """Upsert the PR row from GitHub's own view of it (not the agent's claim). Idempotent."""
    row = await s.scalar(
        select(PullRequest).where(PullRequest.repository_id == repo.id, PullRequest.number == pr.number)
    )
    created = row is None
    if row is None:
        row = PullRequest(
            repository_id=repo.id,
            number=pr.number,
            github_pr_id=pr.id,
            head_branch=pr.head_ref,
            head_sha=pr.head_sha,
        )
        s.add(row)
    row.task_id = task_id
    row.url, row.title, row.base_branch = pr.url, pr.title[:255], pr.base_ref
    if row.head_sha != pr.head_sha:
        row.head_sha = pr.head_sha
        row.ci_status = CIStatus.PENDING
    row.state = PullRequestState.MERGED if pr.merged else PullRequestState(pr.state)
    await s.flush()
    if created:
        record_event(
            s,
            event_type="github.pr_opened",
            actor=actor,
            entity_type="pull_request",
            entity_id=row.id,
            project_id=repo.project_id,
            data={"number": pr.number, "url": pr.url, "branch": pr.head_ref, "head_sha": pr.head_sha},
        )
    return row


# --------------------------------------------------------------------------- CI


_TEST_STATUS = {
    CIStatus.SUCCESS: TestRunStatus.PASSED,
    CIStatus.FAILURE: TestRunStatus.FAILED,
    CIStatus.NEUTRAL: TestRunStatus.ERROR,
}


async def apply_ci(s: AsyncSession, pr: PullRequest, ci: CIResult, *, sha: str, source: str) -> bool:
    """Record a CI verdict for the PR's head SHA. Returns True if it finished CI for that SHA just now."""
    if sha != pr.head_sha:
        return False  # a result for an older commit
    pr.ci_checked_at = utcnow()
    status = CIStatus(ci.status)
    if status == CIStatus.PENDING or pr.ci_status != CIStatus.PENDING:
        return False
    pr.ci_status = status
    repo = await s.get(GitHubRepository, pr.repository_id)
    project_id = repo.project_id if repo else None
    existing = await s.scalar(
        select(TestRun.id).where(
            TestRun.pull_request_id == pr.id, TestRun.head_sha == sha, TestRun.source == TestRunSource.CI
        )
    )
    if existing is None and pr.task_id is not None:
        run = TestRun(
            task_id=pr.task_id,
            pull_request_id=pr.id,
            source=TestRunSource.CI,
            head_sha=sha,
            status=_TEST_STATUS[status],
            total=ci.total,
            failed=ci.failed,
            github_check_suite_id=ci.check_suite_id,
        )
        s.add(run)
        await s.flush()
        record_event(
            s,
            event_type="testrun.completed",
            actor=SYSTEM,
            entity_type="test_run",
            entity_id=run.id,
            project_id=project_id,
            data={"source": "ci", "status": run.status.value, "total": ci.total, "failed": ci.failed},
        )
    record_event(
        s,
        event_type="github.ci_completed",
        actor=SYSTEM,
        entity_type="pull_request",
        entity_id=pr.id,
        project_id=project_id,
        data={
            "number": pr.number,
            "status": status.value,
            "head_sha": sha,
            "via": source,
            "runs": ci.runs[:20],
        },
    )
    await wake_runs_waiting_for_ci(s, pr)
    return True


async def wake_runs_waiting_for_ci(s: AsyncSession, pr: PullRequest) -> int:
    runs = (
        await s.scalars(
            select(WorkflowRun).where(WorkflowRun.status == WorkflowStatus.INTERRUPTED).with_for_update()
        )
    ).all()
    woken = 0
    for run in runs:
        pending = run.pending_interrupt or {}
        if pending.get("kind") == "ci" and pending.get("pull_request_id") == str(pr.id):
            run.status = WorkflowStatus.QUEUED
            run.resume_payload = {"pull_request_id": str(pr.id), "ci_status": pr.ci_status.value}
            record_event(
                s,
                event_type="workflow.resumed",
                actor=SYSTEM,
                entity_type="workflow_run",
                entity_id=run.id,
                project_id=run.project_id,
                data={
                    "reason": "ci_completed",
                    "pull_request_id": str(pr.id),
                    "ci_status": pr.ci_status.value,
                },
            )
            woken += 1
    return woken


async def poll_ci(
    sessionmaker: async_sessionmaker[AsyncSession],
    github: SourceControl,
    *,
    min_interval_seconds: int,
    timeout_minutes: int,
) -> dict[str, int]:
    """Check open PRs whose CI is pending. A PR with no CI result after `timeout_minutes` is closed as neutral
    (the repository may have no CI), so a workflow never waits forever."""
    counts = {"checked": 0, "completed": 0, "timed_out": 0, "errors": 0}
    cutoff = utcnow() - timedelta(seconds=min_interval_seconds)
    async with sessionmaker() as s:
        rows = (
            await s.execute(
                select(
                    PullRequest.id,
                    GitHubRepository.full_name,
                    PullRequest.head_sha,
                    (PullRequest.created_at < utcnow() - timedelta(minutes=timeout_minutes)).label("expired"),
                )
                .join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id)
                .where(
                    PullRequest.state == PullRequestState.OPEN,
                    PullRequest.ci_status == CIStatus.PENDING,
                    (PullRequest.ci_checked_at.is_(None)) | (PullRequest.ci_checked_at < cutoff),
                )
                .limit(50)
            )
        ).all()
    for pr_id, full_name, sha, expired in rows:
        counts["checked"] += 1
        try:
            ci = await github.ci_status(full_name, sha)
        except GitHubError as exc:
            counts["errors"] += 1
            log.warning("ci_poll_failed", pull_request_id=str(pr_id), error=str(exc)[:200])
            continue
        async with sessionmaker() as s, s.begin():
            pr = await s.get(PullRequest, pr_id, with_for_update=True)
            if pr is None:
                continue
            if ci.status == "pending" and expired:
                ci = CIResult("neutral", ci.total, ci.failed, ci.runs, ci.check_suite_id)
                counts["timed_out"] += 1
            if await apply_ci(s, pr, ci, sha=sha, source="poll"):
                counts["completed"] += 1
    return counts
