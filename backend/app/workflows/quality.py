"""Lifecycle stages 12-17 (Phase 6): QA, rework, Supervisor code review, human approvals, merge, release.

Per task, after CI:

    ci_wait → qa ─pass→ review(_wait) ─approve→ [security_approval] → code_approval ─approve→ merge
               │fail             │request_changes (≤ REVIEW_MAX_AUTO_ROUNDS)    │changes      │conflict
               ├→ rework (bug) → fix(_wait) → pr(_wait) → ci_wait …  ←────────┘             │
               └→ escalate (intervention; after REWORK_MAX_ATTEMPTS) ←──────────────────────┘
    merge → task_result → pick_task

When no task is ready: release_start → release(_wait) (Supervisor deliverable.validate) → release_approval →
deploy_approval → deploy_prep (deployment document; nothing is deployed automatically) → close.

Agents never approve or merge: every gate is a human approval (security and deployment need an admin), and
the platform merges only after a recorded code-review approval.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import structlog
from aiep_contracts.quality import SKILL_CODE_REVIEW, SKILL_DELIVERABLE, SKILL_FIX, CodeReview
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from sqlalchemy import select

from app.core.errors import AppError
from app.domain.enums import (
    ActorType,
    ApprovalType,
    ArtifactKind,
    CIStatus,
    Priority,
    ProjectStatus,
    PullRequestState,
    TaskKind,
    TaskStatus,
)
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.github.port import GitHubError
from app.persistence.models import Artifact, GitHubRepository, Project, PullRequest, Task
from app.services import approvals as approval_svc
from app.services import tasks as task_svc
from app.services.artifacts import save_json_artifact
from app.services.executions import SkillOutcome
from app.workflows.design import _step, delegated_step
from app.workflows.development import (
    ENGINEER,
    TOOLS_RETRY,
    _bind_tools,
    _key,
    _label,
    _task_id,
    implement_inputs,
)
from app.workflows.lifecycle import LifecycleState, WorkflowDeps, _enter, _ids, _mark, _set_project_status

log = structlog.get_logger(__name__)
SUPERVISOR = "supervisor-agent"
QA_STEPS = ["fix", "review", "release"]


async def _pr(deps: WorkflowDeps, state: LifecycleState) -> tuple[PullRequest, GitHubRepository]:
    async with deps.sessionmaker() as s:
        pr = await s.get(PullRequest, uuid.UUID(str(state["pr_id"])))
        repo = await s.get(GitHubRepository, pr.repository_id) if pr else None
    if pr is None or repo is None:
        raise AppError("pull request not found")
    return pr, repo


async def _ask(
    deps: WorkflowDeps,
    state: LifecycleState,
    *,
    node: str,
    type_: ApprovalType,
    subject: str,
    context: dict[str, Any],
    requested_by: str,
) -> dict[str, Any]:
    """Request a human approval (idempotent per subject) and wait for the decision."""
    project_id, run_id = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, node)
        approval = await approval_svc.ensure_pending(
            s,
            project_id=project_id,
            workflow_run_id=run_id,
            type_=type_,
            subject_key=subject,
            context=context,
            requested_by=requested_by,
            actor=Principal(ActorType.AGENT, requested_by) if requested_by.endswith("-agent") else SYSTEM,
            ttl_hours=deps.settings.approval_ttl_hours,
        )
        approval_id = str(approval.id)
    answer: dict[str, Any] = interrupt({"kind": "approval", "approval_id": approval_id, "type": type_.value})
    if answer.get("approval_id") != approval_id:
        raise AppError("resume payload does not match the pending approval")
    return answer


def _changes(answer: dict[str, Any], state: LifecycleState, who: str) -> LifecycleState:
    """A person asked for changes: one more fix round with their comment as the feedback."""
    return {
        "gate": "fix",
        "fix_feedback": f"{who} asked for changes:\n{answer.get('comment') or '(no comment)'}",
        "dev_iter": int(state.get("dev_iter") or 0) + 1,
    }


# --------------------------------------------------------------------------- stage 12: QA


async def qa(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Pass when CI passed (or there is no CI and the sandbox tests passed); otherwise collect what failed."""
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "qa")
    pr, repo = await _pr(deps, state)
    tests = state.get("tests_out") or {}
    fix = state.get("fix_out") or {}
    sandbox_failed = (fix.get("tests_passed") if fix else tests.get("tests_passed")) is False
    passed = pr.ci_status == CIStatus.SUCCESS or (pr.ci_status == CIStatus.NEUTRAL and not sandbox_failed)
    feedback = None
    if not passed:
        if pr.ci_status == CIStatus.FAILURE and deps.github is not None:
            details = await deps.github.failure_details(repo.full_name, pr.head_sha)
            feedback = f"CI failed on PR #{pr.number} (commit {pr.head_sha[:8]}):\n{details}"
        else:
            tails = [
                f"$ {' '.join(c.get('command') or [])} -> exit {c.get('exit_code')}\n"
                + str(c.get("output_tail") or "")
                for c in (fix or tests).get("commands") or []
                if c.get("exit_code") not in (0, None)
            ]
            feedback = "Tests failed in the sandbox:\n" + ("\n\n".join(tails[-5:]) or "(no output captured)")
    async with deps.sessionmaker() as s, s.begin():
        record_event(
            s,
            event_type="task.qa_completed",
            actor=SYSTEM,
            entity_type="task",
            entity_id=_task_id(state),
            project_id=project_id,
            data={
                "verdict": "pass" if passed else "fail",
                "ci": pr.ci_status.value,
                "sandbox_failed": sandbox_failed,
                "pull_request": pr.number,
                "head_sha": pr.head_sha,
                "rework": int(state.get("rework") or 0),
            },
        )
    if passed:
        gate = "review"
    elif int(state.get("rework") or 0) < deps.settings.rework_max_attempts:
        gate = "rework"
    else:
        gate = "escalate"
    return {
        "qa": "pass" if passed else "fail",
        "gate": gate,
        "fix_feedback": feedback[:12_000] if feedback else None,
        "escalation": None,
    }


async def rework(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 13: record the failure as a bug under the task (synced to OpenProject), then fix it."""
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "rework")
    attempt = int(state.get("rework") or 0) + 1
    task_id = _task_id(state)
    marker = f"Rework-of: {task_id} #{attempt}"
    async with deps.sessionmaker() as s, s.begin():
        bug = await s.scalar(
            select(Task).where(
                Task.project_id == project_id, Task.kind == TaskKind.BUG, Task.description.contains(marker)
            )
        )
        if bug is None:
            title = f"Fix: {_label(state)} (rework {attempt})"[:255]
            bug = await task_svc.create_task(
                s,
                Principal(ActorType.AGENT, ENGINEER),
                project_id,
                kind=TaskKind.BUG,
                title=title,
                description=f"{state.get('fix_feedback') or 'QA failed.'}\n\n{marker}"[:20_000],
                priority=Priority.HIGH,
                parent_id=task_id,
            )
            bug.assigned_agent = ENGINEER
            await task_svc.update_task(
                s,
                Principal(ActorType.AGENT, ENGINEER),
                bug,
                expected_version=None,
                status=TaskStatus.IN_PROGRESS,
            )
            record_event(
                s,
                event_type="task.rework_created",
                actor=SYSTEM,
                entity_type="task",
                entity_id=bug.id,
                project_id=project_id,
                data={"task_id": str(task_id), "attempt": attempt},
            )
        bug_id = str(bug.id)
    return {
        "rework": attempt,
        "dev_iter": int(state.get("dev_iter") or 0) + 1,
        "bug_ids": list(dict.fromkeys([*(state.get("bug_ids") or []), bug_id])),
    }


async def fix_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    return {
        **await implement_inputs(deps, state),
        "feedback": state.get("fix_feedback") or "Fix the failures.",
    }


async def save_fix(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.LOG,
            name=f"Fix: {_label(state)} (round {state.get('dev_iter')})",
            payload={
                "fix": out.output,
                "feedback": state.get("fix_feedback"),
                "prompt_version": out.prompt_version,
            },
            actor=Principal(ActorType.AGENT, out.agent_name),
            extra={"execution_id": str(out.execution_id), "task_id": str(_task_id(state))},
            a2a_task_id=a2a_id,
        )
    summary = str(out.output.get("summary") or "")
    impl = dict(state.get("impl") or {})
    impl["summary"] = (str(impl.get("summary") or "") + "\n\nFix: " + summary).strip()[:10_000]
    return {"fix_out": out.output, "impl": impl}


# --------------------------------------------------------------------------- stage 15: review


async def review_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    pr, repo = await _pr(deps, state)
    files = await deps.github.pull_files(repo.full_name, pr.number) if deps.github else []
    return {
        "task": state["dev_task"],
        "pr_title": pr.title or "",
        "pr_url": pr.url or "",
        "files": files[:300],
        "ci": {"status": pr.ci_status.value, "head_sha": pr.head_sha},
        "tests_summary": str((state.get("tests_out") or {}).get("summary") or "")[:10_000],
        "implementation_summary": str((state.get("impl") or {}).get("summary") or "")[:10_000],
    }


async def save_code_review(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    project_id, _ = _ids(state)
    rnd = int(state.get("review_rounds") or 0) + 1
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.REVIEW,
            name=f"Code review: {_label(state)} (round {rnd})",
            payload={
                "code_review": out.output,
                "pr_id": state.get("pr_id"),
                "prompt_version": out.prompt_version,
            },
            actor=Principal(ActorType.AGENT, out.agent_name),
            extra={"execution_id": str(out.execution_id), "task_id": str(_task_id(state))},
            a2a_task_id=a2a_id,
        )
    review = CodeReview.model_validate(out.output)
    updates: LifecycleState = {"code_review": out.output, "code_review_artifact_id": str(art.id)}
    if (
        review.verdict == "request_changes"
        and int(state.get("review_rounds") or 0) < deps.settings.review_max_auto_rounds
    ):
        lines = [f"Supervisor code review (round {rnd}): {review.summary}"]
        lines += [
            f"- [{f.severity}] {f.area}{' ' + f.file if f.file else ''}: {f.description} -> {f.suggestion}"
            for f in review.findings
        ]
        return {
            **updates,
            "gate": "fix",
            "review_rounds": rnd,
            "fix_feedback": "\n".join(lines)[:12_000],
            "dev_iter": int(state.get("dev_iter") or 0) + 1,
        }
    return {**updates, "gate": "security_approval" if review.security_blockers() else "code_approval"}


def _review_context(state: LifecycleState, pr: PullRequest) -> dict[str, Any]:
    review = state.get("code_review") or {}
    return {
        "task_id": str(_task_id(state)),
        "task": _label(state),
        "pull_request_id": str(pr.id),
        "pr_number": pr.number,
        "pr_url": pr.url,
        "head_sha": pr.head_sha,
        "ci_status": pr.ci_status.value,
        "code_review_artifact_id": state.get("code_review_artifact_id"),
        "supervisor_verdict": review.get("verdict"),
        "findings": len(review.get("findings") or []),
        "rework": int(state.get("rework") or 0),
    }


async def security_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    pr, _ = await _pr(deps, state)
    review = CodeReview.model_validate(state.get("code_review") or {})
    answer = await _ask(
        deps,
        state,
        node="security_approval",
        type_=ApprovalType.SECURITY,
        subject=f"security:{pr.id}:{pr.head_sha}",
        context={
            **_review_context(state, pr),
            "security_findings": [f.model_dump() for f in review.security_blockers()],
        },
        requested_by=SUPERVISOR,
    )
    decision = answer.get("decision")
    if decision == "approve":
        return {"gate": "code_approval"}
    if decision == "request_changes":
        return _changes(answer, state, "The security reviewer")
    return {"gate": "task_result", "task_outcome": "blocked", "task_reason": f"security review {decision}"}


async def code_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    if not deps.settings.code_review_approval_required:
        await _mark(deps, state, "code_approval")
        return {"gate": "merge"}
    pr, _ = await _pr(deps, state)
    answer = await _ask(
        deps,
        state,
        node="code_approval",
        type_=ApprovalType.CODE_REVIEW,
        subject=f"code_review:{pr.id}:{pr.head_sha}",
        context=_review_context(state, pr),
        requested_by=SUPERVISOR,
    )
    decision = answer.get("decision")
    if decision == "approve":
        return {"gate": "merge"}
    if decision == "request_changes":
        return _changes(answer, state, "The code reviewer")
    return {"gate": "task_result", "task_outcome": "blocked", "task_reason": f"code review {decision}"}


async def merge(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Squash-merge after the recorded human approval (the head must still be the approved commit)."""
    deps = runtime.context
    await _mark(deps, state, "merge")
    if not deps.settings.merge_on_approval or deps.github is None:
        return {"gate": "task_result", "task_outcome": "in_review"}  # a person merges on GitHub
    pr, repo = await _pr(deps, state)
    if pr.state == PullRequestState.MERGED:
        return {"gate": "task_result", "task_outcome": "done"}
    try:
        sha = await deps.github.merge_pull(
            repo.full_name, pr.number, pr.head_sha, f"{pr.title or _label(state)} (#{pr.number})"
        )
    except GitHubError as exc:
        if exc.retryable:
            raise
        async with deps.sessionmaker() as s, s.begin():
            record_event(
                s,
                event_type="github.pr_merge_failed",
                actor=SYSTEM,
                entity_type="pull_request",
                entity_id=pr.id,
                project_id=repo.project_id,
                data={"number": pr.number, "error": str(exc)[:300]},
            )
        return {"gate": "escalate", "escalation": f"Merging PR #{pr.number} failed: {exc}"}
    async with deps.sessionmaker() as s, s.begin():
        row = await s.get(PullRequest, pr.id, with_for_update=True)
        assert row is not None
        if row.state != PullRequestState.MERGED:
            row.state = PullRequestState.MERGED
            record_event(
                s,
                event_type="github.pr_merged",
                actor=SYSTEM,
                entity_type="pull_request",
                entity_id=row.id,
                project_id=repo.project_id,
                data={"number": row.number, "merge_sha": sha, "approved_head": pr.head_sha},
            )
    return {"gate": "task_result", "task_outcome": "done"}


async def escalate(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Bounded loops end with a person: try again, give directions, or stop working on this task."""
    deps = runtime.context
    reason = state.get("escalation") or (f"QA still fails after {int(state.get('rework') or 0)} fix attempts")
    pr, _ = await _pr(deps, state)
    answer = await _ask(
        deps,
        state,
        node="escalate",
        type_=ApprovalType.INTERVENTION,
        subject=f"intervention:{_task_id(state)}:{state.get('dev_iter')}:{reason[:40]}",
        context={
            **_review_context(state, pr),
            "reason": reason,
            "last_feedback": (state.get("fix_feedback") or "")[:4000],
        },
        requested_by="platform",
    )
    decision = answer.get("decision")
    merging = bool(state.get("escalation"))
    if decision == "approve":  # try again (merge retried, or a fresh budget of fix rounds)
        if merging:
            return {"gate": "merge", "escalation": None}
        return {"gate": "fix", "rework": 0, "dev_iter": int(state.get("dev_iter") or 0) + 1}
    if decision == "request_changes":
        return {
            **_changes(answer, state, "The person handling the escalation"),
            "escalation": None,
            "rework": 0,
        }
    return {"gate": "task_result", "task_outcome": "blocked", "task_reason": f"intervention {decision}"}


# --------------------------------------------------------------------------- stages 16-17: release


async def release_start(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "release_start")
        project = await s.get(Project, project_id, with_for_update=True)
        assert project is not None
        await _set_project_status(s, project, ProjectStatus.QA, SYSTEM)
    return {}


async def deliverable_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    from app.services.development import plan_ref

    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s:
        tasks = (
            await s.scalars(
                select(Task)
                .where(Task.project_id == project_id, Task.kind == TaskKind.TASK)
                .order_by(Task.created_at)
            )
        ).all()
        prs = {
            p.task_id: p
            for p in (
                await s.scalars(
                    select(PullRequest)
                    .join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id)
                    .where(GitHubRepository.project_id == project_id)
                    .order_by(PullRequest.created_at)
                )
            ).all()
        }
        repo = await s.scalar(select(GitHubRepository).where(GitHubRepository.project_id == project_id))
    return {
        "srs": state.get("srs") or {},
        "repository": repo.full_name if repo else "",
        "tasks": [
            {
                "ref": plan_ref(t),
                "title": t.title,
                "status": t.status.value,
                "pr_url": prs[t.id].url if t.id in prs else None,
                "ci_status": prs[t.id].ci_status.value if t.id in prs else None,
            }
            for t in tasks
        ],
    }


async def save_deliverable(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.REVIEW,
            name="Deliverable validation and release notes",
            payload={"deliverable": out.output, "prompt_version": out.prompt_version},
            actor=Principal(ActorType.AGENT, out.agent_name),
            extra={"execution_id": str(out.execution_id)},
            a2a_task_id=a2a_id,
        )
    return {"deliverable": out.output, "deliverable_artifact_id": str(art.id)}


async def release_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    if not deps.settings.release_approval_required:
        await _mark(deps, state, "release_approval")
        return {"gate": "deploy_approval"}
    report = state.get("deliverable") or {}
    coverage = report.get("requirement_coverage") or {}
    answer = await _ask(
        deps,
        state,
        node="release_approval",
        type_=ApprovalType.RELEASE,
        subject=f"release:{state.get('deliverable_artifact_id')}",
        context={
            "deliverable_artifact_id": state.get("deliverable_artifact_id"),
            "srs_artifact_id": state.get("srs_artifact_id"),
            "supervisor_verdict": report.get("verdict"),
            "gaps": report.get("gaps") or [],
            "covered": sum(1 for v in coverage.values() if v == "covered"),
            "requirements": len(coverage),
            "pull_requests": len(state.get("dev_prs") or []),
        },
        requested_by=SUPERVISOR,
    )
    decision = answer.get("decision")
    if decision == "approve":
        return {"gate": "deploy_approval"}
    async with deps.sessionmaker() as s, s.begin():
        project = await s.get(Project, project_id, with_for_update=True)
        assert project is not None
        who = Principal(ActorType.USER, str(answer.get("decided_by") or "system"))
        new = (
            ProjectStatus.BLOCKED
            if decision in ("reject", approval_svc.EXPIRED)
            else ProjectStatus.DEVELOPMENT
        )
        await _set_project_status(s, project, new, who)
    outcome = {"request_changes": "release_changes_requested", "reject": "release_rejected"}.get(
        str(decision), "release_approval_expired"
    )
    return {"gate": END, "outcome": outcome}


async def deploy_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """No deployment without a recorded human deployment approval (admin)."""
    deps = runtime.context
    if not deps.settings.deployment_approval_required:
        await _mark(deps, state, "deploy_approval")
        return {"gate": "deploy_prep"}
    answer = await _ask(
        deps,
        state,
        node="deploy_approval",
        type_=ApprovalType.DEPLOYMENT,
        subject=f"deployment:{state.get('deliverable_artifact_id')}",
        context={
            "deliverable_artifact_id": state.get("deliverable_artifact_id"),
            "pull_requests": len(state.get("dev_prs") or []),
            "note": "Approving records the go-ahead and produces the deployment document; the platform does "
            "not deploy by itself.",
        },
        requested_by="platform",
    )
    if answer.get("decision") == "approve":
        return {"gate": "deploy_prep"}
    return {"gate": END, "outcome": "deployment_not_approved"}


async def deploy_prep(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    await _mark(deps, state, "deploy_prep")
    async with deps.sessionmaker() as s, s.begin():
        project = await s.get(Project, project_id, with_for_update=True)
        repo = await s.scalar(select(GitHubRepository).where(GitHubRepository.project_id == project_id))
        merged = (
            await s.scalars(
                select(PullRequest)
                .join(GitHubRepository, GitHubRepository.id == PullRequest.repository_id)
                .where(
                    GitHubRepository.project_id == project_id, PullRequest.state == PullRequestState.MERGED
                )
            )
        ).all()
        assert project is not None
        report = state.get("deliverable") or {}
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.DEPLOY_DOC,
            name="Deployment document",
            payload={
                "project": project.name,
                "repository": repo.full_name if repo else None,
                "release_notes": report.get("release_notes") or "",
                "merged_pull_requests": [
                    {"number": p.number, "url": p.url, "title": p.title} for p in merged
                ],
                "requirement_coverage": report.get("requirement_coverage") or {},
                "known_gaps": report.get("gaps") or [],
                "checklist": [
                    "Configuration and secrets provided for the target environment",
                    "Database migrations reviewed and backed up before applying",
                    "CI green on the release commit of the default branch",
                    "Monitoring and alerts in place; owner on call during rollout",
                ],
                "rollback": "Redeploy the previous release tag; restore the database backup if migrations "
                "ran.",
            },
            actor=SYSTEM,
            extra={},
        )
        await _set_project_status(s, project, ProjectStatus.RELEASE, SYSTEM)
        record_event(
            s,
            event_type="release.prepared",
            actor=SYSTEM,
            entity_type="project",
            entity_id=project_id,
            project_id=project_id,
            data={"deploy_doc_artifact_id": str(art.id), "merged_pull_requests": len(merged)},
        )
    return {"deploy_doc_artifact_id": str(art.id)}


async def close(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "close")
        project = await s.get(Project, project_id, with_for_update=True)
        assert project is not None
        artifacts = len((await s.scalars(select(Artifact.id).where(Artifact.project_id == project_id))).all())
        await _set_project_status(s, project, ProjectStatus.COMPLETED, SYSTEM)
        record_event(
            s,
            event_type="project.completed",
            actor=SYSTEM,
            entity_type="project",
            entity_id=project_id,
            project_id=project_id,
            data={"artifacts": artifacts, "pull_requests": len(state.get("dev_prs") or [])},
        )
    return {"outcome": "completed"}


# --------------------------------------------------------------------------- wiring


def _gate(default: str) -> Callable[[LifecycleState], str]:
    def route(state: LifecycleState) -> str:
        return str(state.get("gate") or default)

    return route


def _wait_route(name: str, after: Callable[[LifecycleState], str]) -> Callable[[LifecycleState], str]:
    def route(state: LifecycleState) -> str:
        status = _step(state, name).get("status")
        if status == "retry":
            return name
        if status == "failed":
            return "halt"
        return after(state)

    return route


def add_quality_stages(g: StateGraph[Any, Any, Any, Any]) -> list[str]:
    """Wire stages 12-17. Entry points: `qa` (after ci_wait) and `release_start` (no task left)."""
    task_steps = ["fix", "pr", "task_result", "security_approval", "code_approval", "merge", "escalate"]
    g.add_node("qa", qa, retry_policy=TOOLS_RETRY)
    g.add_node("rework", rework)
    g.add_conditional_edges("qa", _gate("review"), ["review", "rework", "escalate"])
    g.add_edge("rework", "fix")

    fix, fix_wait = delegated_step(
        "fix", SKILL_FIX, fix_inputs, save_fix, key_of=_key("fix"), bind=_bind_tools(), task_of=_task_id
    )
    g.add_node("fix", fix)
    g.add_node("fix_wait", fix_wait, retry_policy=TOOLS_RETRY)
    g.add_edge("fix", "fix_wait")
    g.add_conditional_edges("fix_wait", _wait_route("fix", lambda s: "pr"), ["fix", "halt", "pr"])

    review, review_wait = delegated_step(
        "review", SKILL_CODE_REVIEW, review_inputs, save_code_review, key_of=_key("review"), task_of=_task_id
    )
    g.add_node("review", review, retry_policy=TOOLS_RETRY)
    g.add_node("review_wait", review_wait, retry_policy=TOOLS_RETRY)
    g.add_edge("review", "review_wait")
    g.add_conditional_edges(
        "review_wait",
        _wait_route("review", _gate("code_approval")),
        ["review", "halt", "fix", "security_approval", "code_approval"],
    )
    for name, fn in (
        ("security_approval", security_approval),
        ("code_approval", code_approval),
        ("escalate", escalate),
    ):
        g.add_node(name, fn)
        g.add_conditional_edges(name, _gate("task_result"), task_steps)
    g.add_node("merge", merge, retry_policy=TOOLS_RETRY)
    g.add_conditional_edges("merge", _gate("task_result"), ["task_result", "escalate"])

    g.add_node("release_start", release_start)
    release, release_wait = delegated_step(
        "release",
        SKILL_DELIVERABLE,
        deliverable_inputs,
        save_deliverable,
        key_of=lambda s: f"{s['run_id']}:release:{len(s.get('dev_prs') or [])}",
    )
    g.add_node("release", release)
    g.add_node("release_wait", release_wait)
    g.add_edge("release_start", "release")
    g.add_edge("release", "release_wait")
    g.add_conditional_edges(
        "release_wait",
        _wait_route("release", lambda s: "release_approval"),
        ["release", "halt", "release_approval"],
    )
    g.add_node("release_approval", release_approval)
    g.add_conditional_edges("release_approval", _gate("deploy_approval"), ["deploy_approval", END])
    g.add_node("deploy_approval", deploy_approval)
    g.add_conditional_edges("deploy_approval", _gate("deploy_prep"), ["deploy_prep", END])
    g.add_node("deploy_prep", deploy_prep)
    g.add_node("close", close)
    g.add_edge("deploy_prep", "close")
    g.add_edge("close", END)
    return list(QA_STEPS)
