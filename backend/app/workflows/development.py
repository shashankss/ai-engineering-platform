"""Lifecycle stages 8-11 (Phase 5): pick a ready task, implement it and its tests in a sandboxed workspace
through MCP tools, open a pull request, and wait for CI.

    done → repo → pick_task ─none/limit→ dev_done → END
                     ↑ │ task
                     │ workspace → implement(_wait) → tests(_wait) → pr(_wait) → ci_wait → task_result ─┐
                     └────────────────────────────────────────────────────────────────────────────────┘

- `repo` waits (interrupt kind "repository") until a GitHub repository is linked, unless GITHUB_DEFAULT_REPO
  links one automatically.
- Agent steps are asynchronous A2A delegations (see design.py). Each gets a tool token minted for its own
  execution and bound to the task's workspace and branch; the token never reaches the database.
- `ci_wait` interrupts (kind "ci") until a webhook or the CI poller records the PR's result.
- The task goes to `in_review` when CI passes (a person reviews and merges: agents cannot), or `blocked`
  when it fails (rework arrives in Phase 6). At most DEV_MAX_TASKS_PER_RUN tasks per run.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import structlog
from aiep_contracts.development import SKILL_IMPLEMENT, SKILL_PR, SKILL_TESTS, PrOutput
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy, interrupt
from sqlalchemy import select, true

from app.core.errors import AppError
from app.domain.enums import (
    ActorType,
    ArtifactKind,
    CIStatus,
    TaskKind,
    TaskStatus,
    TestRunSource,
    TestRunStatus,
)
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.github.port import GitHubError
from app.integrations.tools.port import ToolsUnavailable
from app.persistence.models import GitHubRepository, Project, PullRequest, Task, TestRun, Workspace
from app.services import development as dev_svc
from app.services import repositories as repo_svc
from app.services import tasks as task_svc
from app.services.artifacts import save_json_artifact
from app.services.executions import SkillOutcome
from app.workflows.design import _step, delegated_step
from app.workflows.lifecycle import LifecycleState, WorkflowDeps, _ids, _mark

log = structlog.get_logger(__name__)
ENGINEER = "engineering-agent"
DEV_STEPS = ["implement", "tests", "pr"]


class DevelopmentNotConfigured(AppError):
    pass


def _retry_tools(exc: Exception) -> bool:
    return (isinstance(exc, ToolsUnavailable) and exc.retryable) or (
        isinstance(exc, GitHubError) and exc.retryable
    )


TOOLS_RETRY = RetryPolicy(max_attempts=4, initial_interval=5.0, backoff_factor=3.0, retry_on=_retry_tools)


def _task_id(state: LifecycleState) -> uuid.UUID:
    return uuid.UUID(str((state.get("dev_task") or {})["task_id"]))


# --------------------------------------------------------------------------- stage 8: repository and task


async def repo(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "repo")
    if deps.workspaces is None or not deps.settings.tools_enabled:
        raise DevelopmentNotConfigured("tools are not configured (MCP_TOKEN_SECRET, MCP_ADMIN_TOKEN)")
    if deps.github is None:
        raise DevelopmentNotConfigured("GitHub is not configured (GITHUB_TOKEN)")
    async with deps.sessionmaker() as s, s.begin():
        linked = await repo_svc.get_repository(s, project_id)
        if linked is None and deps.settings.github_default_repo:
            linked = await repo_svc.link_repository(
                s, deps.github, project_id, deps.settings.github_default_repo, SYSTEM
            )
        repo_id = str(linked.id) if linked else None
    if repo_id is None:
        interrupt({"kind": "repository", "project_id": str(project_id)})
        async with deps.sessionmaker() as s:
            linked = await repo_svc.get_repository(s, project_id)
        if linked is None:
            raise AppError("no GitHub repository is linked to this project")
        repo_id = str(linked.id)
    return {"repo_id": repo_id}


async def pick_task(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "pick_task")
    seen = list(state.get("dev_seen") or [])
    after = "release_start" if deps.settings.qa_stage_enabled else "dev_done"
    limit = deps.settings.dev_max_tasks_per_run
    if limit and int(state.get("dev_count") or 0) >= limit:
        return {"dev_task": None, "next": "dev_done"}
    agent = Principal(ActorType.AGENT, ENGINEER)
    async with deps.sessionmaker() as s, s.begin():
        # Replay safety: a task this node already started (before a crash) is resumed, not skipped.
        task = await s.scalar(
            select(Task)
            .where(
                Task.project_id == project_id,
                Task.kind == TaskKind.TASK,
                Task.status == TaskStatus.IN_PROGRESS,
                Task.assigned_agent == ENGINEER,
                Task.id.not_in([uuid.UUID(x) for x in seen]) if seen else true(),
            )
            .order_by(Task.created_at)
            .limit(1)
        ) or await dev_svc.next_ready_task(s, project_id, set(seen))
        if task is None:
            return {"dev_task": None, "next": after}
        brief = await dev_svc.task_brief(s, task, state.get("srs"))
        if task.status != TaskStatus.IN_PROGRESS:
            await task_svc.update_task(s, agent, task, expected_version=None, status=TaskStatus.IN_PROGRESS)
        if task.assigned_agent != ENGINEER:
            task.assigned_agent = ENGINEER
            record_event(
                s,
                event_type="task.assigned",
                actor=SYSTEM,
                entity_type="task",
                entity_id=task.id,
                project_id=project_id,
                data={"agent": ENGINEER},
            )
    steps = {k: v for k, v in (state.get("steps") or {}).items() if k not in DEV_STEPS}
    return {
        "dev_task": brief.model_dump(mode="json"),
        "dev_seen": [*seen, str(task.id)],
        "steps": steps,
        "impl": None,
        "tests_out": None,
        "pr": None,
        "pr_id": None,
        "ws_key": None,
        "ci": None,
        "next": "workspace",
        # Phase 6 per-task loop state
        "dev_iter": 0,
        "rework": 0,
        "review_rounds": 0,
        "bug_ids": [],
        "fix_feedback": None,
        "fix_out": None,
        "code_review": None,
        "escalation": None,
        "task_outcome": None,
        "task_reason": None,
        "gate": None,
    }


async def workspace(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Clone the repo on the task branch and start the sandbox (idempotent; reuses a pushed branch)."""
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "workspace")
    assert deps.workspaces is not None
    async with deps.sessionmaker() as s, s.begin():
        project = await s.get(Project, project_id)
        task = await s.get(Task, _task_id(state))
        linked = await s.get(GitHubRepository, uuid.UUID(str(state["repo_id"])))
        if project is None or task is None or linked is None:
            raise AppError("project, task or repository disappeared")
        ws = await dev_svc.ensure_workspace(s, project, task, linked)
        key, repo_name, base, branch = ws.key, ws.repo_full_name, ws.base_branch, ws.branch
    head = await deps.workspaces.prepare(key, repo_name, base, branch)
    async with deps.sessionmaker() as s, s.begin():
        row = await s.scalar(select(Workspace).where(Workspace.key == key))
        if row is not None:
            row.head_sha = head
    log.info("workspace_ready", project_id=str(project_id), workspace=key, branch=branch)
    return {"ws_key": key}


# --------------------------------------------------------------------------- stages 9-10: agent steps


def _bind_tools() -> Any:
    async def bind(deps: WorkflowDeps, state: LifecycleState) -> Callable[[uuid.UUID], dict[str, Any]]:
        project_id, _ = _ids(state)
        async with deps.sessionmaker() as s:
            project = await s.get(Project, project_id)
            ws = await s.scalar(select(Workspace).where(Workspace.key == state["ws_key"]))
        if project is None or ws is None:
            raise AppError("workspace not found")

        def tools(execution_id: uuid.UUID) -> dict[str, Any]:
            access = dev_svc.tool_access(deps.settings, project, ws, execution_id, ENGINEER)
            return {"tools": access.model_dump(mode="json")}

        return tools

    return bind


def _key(name: str) -> Callable[[LifecycleState], str]:
    def key(state: LifecycleState) -> str:
        # dev_iter grows with every fix round: pr.submit after a fix is a new A2A task (same PR, new commit)
        return f"{state['run_id']}:{name}:{_task_id(state)}:{int(state.get('dev_iter') or 0)}"

    return key


async def implement_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    return {
        "task": state["dev_task"],
        "architecture": state.get("arch"),
        "schema_design": state.get("schema_design"),
        "api_design": state.get("api_design"),
        "feedback": state.get("dev_feedback"),
        "max_steps": deps.settings.dev_max_agent_steps,
    }


async def tests_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    return {
        "task": state["dev_task"],
        "implementation_summary": str((state.get("impl") or {}).get("summary") or "")[:10_000],
        "max_steps": deps.settings.dev_max_agent_steps,
    }


async def pr_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    impl, tests = state.get("impl") or {}, state.get("tests_out") or {}
    summary = str(impl.get("summary") or "").strip()
    if tests.get("summary"):
        summary += "\n\n### Tests\n" + str(tests["summary"]).strip()
    return {"task": state["dev_task"], "summary": summary[:20_000], "tests_passed": tests.get("tests_passed")}


def _label(state: LifecycleState) -> str:
    t = state.get("dev_task") or {}
    return f"{t.get('ref') or ''} {t.get('title') or ''}".strip()[:120]


async def save_implementation(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.LOG,
            name=f"Implementation: {_label(state)}",
            payload={
                "implementation": out.output,
                "task": state.get("dev_task"),
                "prompt_version": out.prompt_version,
            },
            actor=Principal(ActorType.AGENT, out.agent_name),
            extra={"execution_id": str(out.execution_id), "task_id": str(_task_id(state))},
            a2a_task_id=a2a_id,
        )
    return {"impl": out.output, "impl_artifact_id": str(art.id)}


async def save_tests(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    project_id, _ = _ids(state)
    passed = out.output.get("tests_passed")
    status = (
        TestRunStatus.PASSED if passed else TestRunStatus.FAILED if passed is False else TestRunStatus.ERROR
    )
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.TEST_REPORT,
            name=f"Sandbox tests: {_label(state)}",
            payload={
                "tests": out.output,
                "task": state.get("dev_task"),
                "prompt_version": out.prompt_version,
            },
            actor=Principal(ActorType.AGENT, out.agent_name),
            extra={"execution_id": str(out.execution_id), "task_id": str(_task_id(state))},
            a2a_task_id=a2a_id,
        )
        commands = out.output.get("commands") or []
        run = TestRun(
            task_id=_task_id(state),
            source=TestRunSource.SANDBOX,
            status=status,
            total=len(commands),
            failed=sum(1 for c in commands if c.get("exit_code") not in (0, None)),
            report_artifact_id=art.id,
        )
        s.add(run)
        await s.flush()
        record_event(
            s,
            event_type="testrun.completed",
            actor=Principal(ActorType.AGENT, out.agent_name),
            entity_type="test_run",
            entity_id=run.id,
            project_id=project_id,
            data={"source": "sandbox", "status": status.value, "task_id": str(_task_id(state))},
        )
    return {"tests_out": out.output, "tests_artifact_id": str(art.id)}


async def save_pr(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    """Record the PR as GitHub reports it (not as the agent claims it)."""
    claimed = PrOutput.model_validate(out.output)
    assert deps.github is not None
    async with deps.sessionmaker() as s:
        linked = await s.get(GitHubRepository, uuid.UUID(str(state["repo_id"])))
    assert linked is not None
    if claimed.no_changes:
        return await _no_changes(deps, state, out, linked, claimed)
    pr = await deps.github.get_pull(linked.full_name, claimed.number)
    if pr.head_ref != claimed.branch:
        raise AppError(f"PR #{pr.number} is for branch {pr.head_ref}, not the task branch {claimed.branch}")
    async with deps.sessionmaker() as s, s.begin():
        linked = await s.get(GitHubRepository, linked.id)
        assert linked is not None
        row = await dev_svc.record_pull_request(
            s, linked, _task_id(state), pr, Principal(ActorType.AGENT, out.agent_name)
        )
        pr_id = str(row.id)
    return {
        "pr": claimed.model_dump(mode="json"),
        "pr_id": pr_id,
        "dev_prs": [*(state.get("dev_prs") or []), pr_id],
    }


async def _no_changes(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, linked: GitHubRepository, claimed: PrOutput
) -> LifecycleState:
    """The task needed no code: its branch has nothing beyond the base (e.g. an earlier task's merged PR
    already did the work). Checked with GitHub, not taken from the agent; then the task is done without a
    PR, CI or review, since there is no change to check."""
    assert deps.github is not None
    ahead = await deps.github.commits_ahead(linked.full_name, claimed.base_branch, claimed.branch)
    if ahead != 0:
        raise AppError(
            f"the agent reported no changes, but {claimed.branch} is {ahead} commit(s) ahead of "
            f"{claimed.base_branch} on GitHub"
        )
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        record_event(
            s,
            event_type="task.no_change_needed",
            actor=Principal(ActorType.AGENT, out.agent_name),
            entity_type="task",
            entity_id=_task_id(state),
            project_id=project_id,
            data={
                "branch": claimed.branch,
                "base_branch": claimed.base_branch,
                "head_sha": claimed.head_sha,
                "reason": f"nothing beyond {claimed.base_branch}: the work is already there",
            },
        )
    log.info("task_no_change_needed", project_id=str(project_id), task_id=str(_task_id(state)))
    return {
        "pr": claimed.model_dump(mode="json"),
        "pr_id": None,
        "task_outcome": "done",
        "task_reason": "no_change_needed",
    }


STEPS = [
    ("implement", SKILL_IMPLEMENT, implement_inputs, save_implementation),
    ("tests", SKILL_TESTS, tests_inputs, save_tests),
    ("pr", SKILL_PR, pr_inputs, save_pr),
]
NEXT = {"implement": "tests", "tests": "pr", "pr": "ci_wait"}


# --------------------------------------------------------------------------- stage 11: CI


class CIStillPending(Exception):
    pass


async def ci_wait(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    pr_id = uuid.UUID(str(state["pr_id"]))
    async with deps.sessionmaker() as s:
        pr = await s.get(PullRequest, pr_id)
        assert pr is not None
        ci, number = pr.ci_status, pr.number
    if ci == CIStatus.PENDING:
        interrupt({"kind": "ci", "pull_request_id": str(pr_id), "number": number})
        async with deps.sessionmaker() as s:
            pr = await s.get(PullRequest, pr_id)
            assert pr is not None
            ci = pr.ci_status
        if ci == CIStatus.PENDING:
            raise CIStillPending(f"CI for PR #{number} has not finished")
    return {"ci": ci.value, "after_ci": "qa" if deps.settings.qa_stage_enabled else "task_result"}


async def task_result(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Final status of the task. With QA (Phase 6): done after review + merge, in_review when a person merges
    on GitHub, blocked when stopped. Without QA (Phase 5): CI passed -> in_review, CI failed -> blocked."""
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "task_result")
    outcome = state.get("task_outcome")
    if outcome:
        new_status = {"done": TaskStatus.DONE, "in_review": TaskStatus.IN_REVIEW}.get(
            str(outcome), TaskStatus.BLOCKED
        )
    else:
        ci = CIStatus(str(state.get("ci") or "neutral"))
        new_status = TaskStatus.BLOCKED if ci == CIStatus.FAILURE else TaskStatus.IN_REVIEW
    agent = Principal(ActorType.AGENT, ENGINEER)
    async with deps.sessionmaker() as s, s.begin():
        task = await s.get(Task, _task_id(state), with_for_update=True)
        if task is not None and task.status != new_status:
            await task_svc.update_task(s, agent, task, expected_version=None, status=new_status)
        if new_status == TaskStatus.DONE:
            for bug_id in state.get("bug_ids") or []:  # the rework bugs were fixed by the merged change
                bug = await s.get(Task, uuid.UUID(bug_id), with_for_update=True)
                if bug is not None and bug.status != TaskStatus.DONE:
                    await task_svc.update_task(s, agent, bug, expected_version=None, status=TaskStatus.DONE)
            if task is not None:
                await dev_svc.roll_up_done(s, task, agent)
    key = str(state.get("ws_key") or "")
    if key and deps.workspaces is not None:
        try:
            await deps.workspaces.destroy(key)
            async with deps.sessionmaker() as s, s.begin():
                await dev_svc.mark_destroyed(s, key)
        except ToolsUnavailable as exc:  # the sandbox reaper removes it after its TTL anyway
            log.warning("workspace_destroy_failed", workspace=key, error=str(exc)[:200])
    log.info(
        "task_developed", project_id=str(project_id), task_id=str(_task_id(state)), status=new_status.value
    )
    return {"dev_count": int(state.get("dev_count") or 0) + 1, "task_outcome": None, "gate": None}


async def dev_done(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    await _mark(runtime.context, state, "dev_done")
    return {"outcome": "prs_opened" if state.get("dev_prs") else "no_ready_tasks"}


# --------------------------------------------------------------------------- wiring


def _route_pick(state: LifecycleState) -> str:
    return "workspace" if state.get("dev_task") else str(state.get("next") or "dev_done")


def _route_ci(state: LifecycleState) -> str:
    return str(state.get("after_ci") or "task_result")


def _route_wait(name: str) -> Callable[[LifecycleState], str]:
    def route(state: LifecycleState) -> str:
        status = _step(state, name).get("status")
        if status == "retry":
            return name
        if status == "failed":
            return "halt"
        if name == "pr" and (state.get("pr") or {}).get("no_changes"):
            return "task_result"  # nothing to check in CI or review: the task is already done
        return NEXT[name]

    return route


def add_development_stages(g: StateGraph[Any, Any, Any, Any]) -> list[str]:
    """Wire stages 8-11 (entry node `repo`); returns the delegated step names (for the halt node)."""
    g.add_node("repo", repo, retry_policy=TOOLS_RETRY)
    g.add_node("pick_task", pick_task)
    g.add_node("workspace", workspace, retry_policy=TOOLS_RETRY)
    for name, skill, inputs, save in STEPS:
        submit, wait = delegated_step(
            name, skill, inputs, save, key_of=_key(name), bind=_bind_tools(), task_of=_task_id
        )
        g.add_node(name, submit)
        g.add_node(f"{name}_wait", wait, retry_policy=TOOLS_RETRY)
        g.add_edge(name, f"{name}_wait")
        targets = [name, "halt", NEXT[name], *(["task_result"] if name == "pr" else [])]
        g.add_conditional_edges(f"{name}_wait", _route_wait(name), targets)
    g.add_node("ci_wait", ci_wait)
    g.add_node("task_result", task_result, retry_policy=TOOLS_RETRY)
    g.add_node("dev_done", dev_done)
    g.add_edge("repo", "pick_task")
    g.add_conditional_edges("pick_task", _route_pick, ["workspace", "dev_done", "release_start"])
    g.add_edge("workspace", "implement")
    g.add_conditional_edges("ci_wait", _route_ci, ["task_result", "qa"])
    g.add_edge("task_result", "pick_task")
    g.add_edge("dev_done", END)
    return [name for name, *_ in STEPS]
