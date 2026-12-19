"""Lifecycle graph v1: stages 1-4 (docs/architecture/system-architecture.md §6).

    intake → analyze → srs → srs_approval ─approve→ op_project → plan → done
                        ↑         │ request_changes (≤ SRS_MAX_REVISIONS)
                        └─────────┘ reject → END (project blocked)

The Supervisor agent *decides* (analysis, SRS, plan); these nodes *act* on its output: artifacts, requirement
status, approvals, tasks. Nodes run in the worker, call services and ports only, and are safe to replay:
LangGraph re-runs a node that failed or was interrupted, so every side effect is idempotent or guarded.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

import structlog
from aiep_contracts.supervisor import (
    SKILL_ANALYZE,
    SKILL_PLAN,
    SKILL_SRS,
    PlanEpic,
    PlanStory,
    PlanTask,
    WorkPlan,
)
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy, interrupt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.circuit import CircuitBreaker
from app.core.config import Settings
from app.core.errors import AppError
from app.domain.enums import (
    ActorType,
    ApprovalDecision,
    ApprovalType,
    ArtifactKind,
    DependencyRelation,
    Priority,
    ProjectStatus,
    RequirementStatus,
    TaskKind,
)
from app.domain.principal import SYSTEM, Principal
from app.events.outbox import record_event
from app.integrations.a2a.port import AgentClient
from app.integrations.github.port import SourceControl
from app.integrations.storage.port import ArtifactStore
from app.integrations.tools.port import WorkspaceProvisioner
from app.persistence.models import AuditEvent, Project, Requirement, Task, WorkflowRun
from app.services import approvals as approval_svc
from app.services import tasks as task_svc
from app.services.agents import NoAgentForSkill
from app.services.artifacts import save_json_artifact
from app.services.executions import SkillFailed, SkillOutcome, run_skill
from app.services.projects import latest_requirement

log = structlog.get_logger(__name__)


@dataclass
class WorkflowDeps:
    sessionmaker: async_sessionmaker[AsyncSession]
    agents: AgentClient
    store: ArtifactStore
    settings: Settings
    redis: Any = None  # circuit breakers; None disables them (tests)
    github: SourceControl | None = None  # Phase 5: verify PRs, CI
    workspaces: WorkspaceProvisioner | None = None  # Phase 5: MCP gateway admin API

    def breakers(self) -> Callable[[str], CircuitBreaker] | None:
        if self.redis is None:
            return None
        return lambda agent: CircuitBreaker(
            self.redis,
            agent,
            threshold=self.settings.circuit_breaker_threshold,
            cooldown_seconds=self.settings.circuit_breaker_cooldown_seconds,
        )


class LifecycleState(TypedDict, total=False):
    project_id: str
    run_id: str
    requirement_id: str
    analysis: dict[str, Any]
    analysis_artifact_id: str
    srs: dict[str, Any]
    srs_artifact_id: str
    srs_revision: int
    feedback: str | None
    decision: str
    plan_artifact_id: str
    tasks_created: int
    outcome: str
    # Stages 5-7 (app/workflows/design.py)
    steps: dict[str, dict[str, Any]]
    halt: dict[str, Any] | None
    arch: dict[str, Any]
    arch_artifact_id: str
    schema_design: dict[str, Any]
    schema_artifact_id: str
    api_design: dict[str, Any]
    api_artifact_id: str
    review: dict[str, Any]
    review_artifact_id: str
    arch_revision: int
    arch_auto_revisions: int
    arch_human_revisions: int
    arch_feedback: str | None
    arch_next: str
    # Stages 8-11 (app/workflows/development.py)
    dev: bool
    repo_id: str
    dev_task: dict[str, Any] | None
    dev_seen: list[str]
    dev_count: int
    dev_prs: list[str]
    dev_feedback: str | None
    ws_key: str | None
    impl: dict[str, Any] | None
    impl_artifact_id: str
    tests_out: dict[str, Any] | None
    tests_artifact_id: str
    pr: dict[str, Any] | None
    pr_id: str | None
    ci: str | None
    next: str
    after_ci: str
    # Stages 12-17 (app/workflows/quality.py)
    dev_iter: int
    qa: str
    gate: str | None
    rework: int
    review_rounds: int
    bug_ids: list[str]
    fix_feedback: str | None
    fix_out: dict[str, Any] | None
    code_review: dict[str, Any] | None
    code_review_artifact_id: str
    escalation: str | None
    task_outcome: str | None
    task_reason: str | None
    deliverable: dict[str, Any]
    deliverable_artifact_id: str
    deploy_doc_artifact_id: str


class InvalidAgentOutput(Exception):
    """The agent returned output that fails the platform's contract validation."""


def _retryable(exc: Exception) -> bool:
    # NoAgentForSkill: right after a worker start the registry refresh may not have run yet.
    return (isinstance(exc, SkillFailed) and exc.retryable) or isinstance(exc, NoAgentForSkill)


# Transient agent/LLM failures (rate limits, timeouts) are retried in-node; anything else fails the run,
# which a person can retry from the UI (it resumes from the last checkpoint).
AGENT_RETRY = RetryPolicy(max_attempts=3, initial_interval=5.0, backoff_factor=3.0, retry_on=_retryable)


def _ids(state: LifecycleState) -> tuple[uuid.UUID, uuid.UUID]:
    return uuid.UUID(state["project_id"]), uuid.UUID(state["run_id"])


async def _enter(s: AsyncSession, state: LifecycleState, node: str) -> None:
    project_id, run_id = _ids(state)
    run = await s.get(WorkflowRun, run_id)
    if run is not None:
        run.current_node = node
    record_event(
        s,
        event_type="workflow.node_entered",
        actor=SYSTEM,
        entity_type="workflow_run",
        entity_id=run_id,
        project_id=project_id,
        data={"node": node},
    )


async def _mark(deps: WorkflowDeps, state: LifecycleState, node: str) -> None:
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, node)


async def _set_project_status(
    s: AsyncSession, project: Project, status: ProjectStatus, actor: Principal
) -> None:
    if project.status == status:
        return
    old = project.status
    project.status = status
    project.version += 1
    record_event(
        s,
        event_type="project.status_changed",
        actor=actor,
        entity_type="project",
        entity_id=project.id,
        project_id=project.id,
        data={"from": old.value, "to": status.value},
    )


async def _requirement_text(deps: WorkflowDeps, state: LifecycleState) -> str:
    async with deps.sessionmaker() as s:
        req = await s.get(Requirement, uuid.UUID(state["requirement_id"]))
        if req is None:
            raise AppError("requirement disappeared")
        return req.raw_text


def _agent(outcome: SkillOutcome) -> Principal:
    return Principal(ActorType.AGENT, outcome.agent_name)


# --------------------------------------------------------------------------- nodes


async def intake(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 1: the requirement was submitted; the project enters planning."""
    deps = runtime.context
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "intake")
        project = await s.get(Project, project_id, with_for_update=True)
        req = await latest_requirement(s, project_id)
        if project is None or req is None:
            raise AppError("project or requirement not found")
        await _set_project_status(s, project, ProjectStatus.PLANNING, SYSTEM)
        return {"requirement_id": str(req.id), "srs_revision": 0, "feedback": None}


async def analyze(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 2a: the Supervisor analyses the requirement."""
    deps = runtime.context
    await _mark(deps, state, "analyze")
    project_id, _ = _ids(state)
    text = await _requirement_text(deps, state)
    out = await run_skill(
        deps.sessionmaker,
        deps.agents,
        project_id=project_id,
        skill=SKILL_ANALYZE,
        inputs={"requirement_text": text},
        workflow_node="analyze",
    )
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.ANALYSIS,
            name="Requirement analysis",
            payload={"analysis": out.output, "prompt_version": out.prompt_version},
            actor=_agent(out),
            extra={"execution_id": str(out.execution_id)},
        )
    return {"analysis": out.output, "analysis_artifact_id": str(art.id)}


async def srs(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 2b: the Supervisor writes (or revises) the SRS with acceptance criteria."""
    deps = runtime.context
    await _mark(deps, state, "srs")
    project_id, _ = _ids(state)
    revision = int(state.get("srs_revision") or 0) + 1
    inputs: dict[str, Any] = {"requirement_text": await _requirement_text(deps, state)}
    if state.get("analysis"):
        inputs["analysis"] = state["analysis"]
    if state.get("feedback") is not None and state.get("srs"):
        inputs["previous_srs"] = state["srs"]
        inputs["reviewer_feedback"] = state["feedback"]
    out = await run_skill(
        deps.sessionmaker,
        deps.agents,
        project_id=project_id,
        skill=SKILL_SRS,
        inputs=inputs,
        workflow_node="srs",
    )
    title = str(out.output.get("title") or "SRS")
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.SRS,
            name=f"{title} (revision {revision})",
            payload={"srs": out.output, "revision": revision, "prompt_version": out.prompt_version},
            actor=_agent(out),
            extra={"execution_id": str(out.execution_id), "revision": revision},
        )
        req = await s.get(Requirement, uuid.UUID(state["requirement_id"]), with_for_update=True)
        assert req is not None
        req.srs_artifact_id = art.id
        req.acceptance_criteria = list(out.output.get("acceptance_criteria") or [])
        req.status = RequirementStatus.ANALYSED
        record_event(
            s,
            event_type="requirement.analysed",
            actor=_agent(out),
            entity_type="requirement",
            entity_id=req.id,
            project_id=project_id,
            data={
                "srs_artifact_id": str(art.id),
                "revision": revision,
                "functional_requirements": len(out.output.get("functional_requirements") or []),
                "acceptance_criteria": len(req.acceptance_criteria),
            },
        )
    return {"srs": out.output, "srs_artifact_id": str(art.id), "srs_revision": revision, "feedback": None}


async def srs_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Human-in-the-loop SRS gate. Interrupts until an approver decides (POST /approvals/{id}/decision)."""
    deps = runtime.context
    project_id, run_id = _ids(state)
    if not deps.settings.srs_approval_required:
        async with deps.sessionmaker() as s, s.begin():
            await _enter(s, state, "srs_approval")
            await _approve_requirement(s, state, SYSTEM, auto=True)
        return {"decision": ApprovalDecision.APPROVE.value}

    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "srs_approval")
        srs_doc = state.get("srs") or {}
        approval = await approval_svc.ensure_pending(
            s,
            project_id=project_id,
            workflow_run_id=run_id,
            type_=ApprovalType.SRS,
            subject_key=state["srs_artifact_id"],
            context={
                "srs_artifact_id": state["srs_artifact_id"],
                "revision": state.get("srs_revision", 1),
                "title": srs_doc.get("title"),
                "summary": srs_doc.get("summary"),
                "functional_requirements": len(srs_doc.get("functional_requirements") or []),
                "acceptance_criteria": len(srs_doc.get("acceptance_criteria") or []),
                "open_questions": len(srs_doc.get("open_questions") or []),
                "revisions_left": max(
                    0, deps.settings.srs_max_revisions - (state.get("srs_revision", 1) - 1)
                ),
            },
            requested_by="supervisor-agent",
            actor=Principal(ActorType.AGENT, "supervisor-agent"),
        )
        approval_id = str(approval.id)

    answer: dict[str, Any] = interrupt({"kind": "approval", "approval_id": approval_id, "type": "srs"})

    if answer.get("approval_id") != approval_id:
        raise AppError("resume payload does not match the pending approval")
    if answer.get("decision") == approval_svc.EXPIRED:
        async with deps.sessionmaker() as s, s.begin():
            await _block_project(s, project_id, SYSTEM, "srs_approval_expired")
        return {"decision": "expired", "outcome": "srs_approval_expired"}
    decision = ApprovalDecision(answer["decision"])
    who = Principal(ActorType.USER, str(answer.get("decided_by") or "unknown"))
    if decision == ApprovalDecision.APPROVE:
        async with deps.sessionmaker() as s, s.begin():
            await _approve_requirement(s, state, who, auto=False)
        return {"decision": decision.value}
    if decision == ApprovalDecision.REQUEST_CHANGES:
        if int(state.get("srs_revision") or 1) > deps.settings.srs_max_revisions:
            async with deps.sessionmaker() as s, s.begin():
                await _block_project(s, project_id, who, "srs_revision_limit")
            return {"decision": decision.value, "outcome": "srs_revision_limit"}
        return {"decision": decision.value, "feedback": str(answer.get("comment") or "")}
    async with deps.sessionmaker() as s, s.begin():
        await _block_project(s, project_id, who, "srs_rejected")
    return {"decision": decision.value, "outcome": "srs_rejected"}


async def _approve_requirement(
    s: AsyncSession, state: LifecycleState, actor: Principal, *, auto: bool
) -> None:
    req = await s.get(Requirement, uuid.UUID(state["requirement_id"]), with_for_update=True)
    assert req is not None
    if req.status != RequirementStatus.APPROVED:
        req.status = RequirementStatus.APPROVED
        record_event(
            s,
            event_type="requirement.approved",
            actor=actor,
            entity_type="requirement",
            entity_id=req.id,
            project_id=req.project_id,
            data={"srs_artifact_id": state.get("srs_artifact_id"), "auto": auto},
        )


async def _block_project(s: AsyncSession, project_id: uuid.UUID, actor: Principal, reason: str) -> None:
    project = await s.get(Project, project_id, with_for_update=True)
    assert project is not None
    await _set_project_status(s, project, ProjectStatus.BLOCKED, actor)
    log.info("workflow_stopped", project_id=str(project_id), reason=reason)


def route_after_approval(state: LifecycleState) -> Literal["op_project", "srs", "__end__"]:
    if state.get("outcome"):
        return "__end__"
    if state.get("decision") == ApprovalDecision.APPROVE.value:
        return "op_project"
    return "srs"


async def op_project(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 3: link the project to Jira (its label in the platform's Jira project). The sync worker does it
    from the row-level outbox; this node only marks it for push. (Node name kept from the OpenProject era:
    LangGraph checkpoints refer to it.)"""
    deps = runtime.context
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "op_project")
        project = await s.get(Project, project_id, with_for_update=True)
        assert project is not None
        if project.jira_label is None:
            project.jira_sync_dirty = True
    return {}


async def plan(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Stage 4: the Supervisor decomposes the SRS into epics/stories/tasks; we create them (synced to
    Jira by the worker). Guarded by a `plan.applied` marker written in the same transaction."""
    deps = runtime.context
    project_id, run_id = _ids(state)
    await _mark(deps, state, "plan")
    async with deps.sessionmaker() as s:
        done = await s.scalar(
            select(AuditEvent).where(
                AuditEvent.event_type == "plan.applied",
                AuditEvent.entity_type == "workflow_run",
                AuditEvent.entity_id == run_id,
            )
        )
        if done is not None:
            return {
                "plan_artifact_id": str(done.payload.get("plan_artifact_id")),
                "tasks_created": int(done.payload.get("tasks_created") or 0),
            }
    out = await run_skill(
        deps.sessionmaker,
        deps.agents,
        project_id=project_id,
        skill=SKILL_PLAN,
        inputs={"srs": state["srs"]},
        workflow_node="plan",
    )
    try:
        work_plan = WorkPlan.model_validate(out.output)  # agent output is untrusted: re-validate
    except ValidationError as exc:
        raise InvalidAgentOutput(f"plan failed validation: {exc.error_count()} errors") from exc
    actor = _agent(out)
    async with deps.sessionmaker() as s, s.begin():
        art = await save_json_artifact(
            s,
            deps.store,
            project_id=project_id,
            kind=ArtifactKind.PLAN,
            name="Work plan",
            payload={
                "plan": out.output,
                "srs_artifact_id": state.get("srs_artifact_id"),
                "prompt_version": out.prompt_version,
            },
            actor=actor,
            extra={"execution_id": str(out.execution_id)},
        )
        created, deps_added, skipped = await apply_plan(s, actor, project_id, work_plan)
        record_event(
            s,
            event_type="plan.applied",
            actor=actor,
            entity_type="workflow_run",
            entity_id=run_id,
            project_id=project_id,
            data={
                "plan_artifact_id": str(art.id),
                "tasks_created": created,
                "dependencies": deps_added,
                "dependencies_skipped": skipped,
            },
        )
    return {"plan_artifact_id": str(art.id), "tasks_created": created}


_PRIORITY = {
    "low": Priority.LOW,
    "normal": Priority.NORMAL,
    "high": Priority.HIGH,
    "critical": Priority.CRITICAL,
}
_KIND = {"epic": TaskKind.EPIC, "story": TaskKind.STORY, "task": TaskKind.TASK}


def _describe(item: PlanEpic | PlanStory | PlanTask) -> str:
    lines = [item.description.strip()] if item.description.strip() else []
    acs = getattr(item, "acceptance_criteria", [])
    if acs:
        lines.append("Acceptance criteria: " + ", ".join(acs))
    est = getattr(item, "estimate_hours", None)
    if est:
        lines.append(f"Estimate: {est:g} h")
    lines.append(f"Plan ref: {item.ref}")
    return "\n\n".join(lines)


async def apply_plan(
    s: AsyncSession, actor: Principal, project_id: uuid.UUID, work_plan: WorkPlan
) -> tuple[int, int, int]:
    by_ref: dict[str, Task] = {}
    for kind, item, parent_ref in work_plan.items():
        task = await task_svc.create_task(
            s,
            actor,
            project_id,
            kind=_KIND[kind],
            title=item.title[:255],
            description=_describe(item),
            priority=_PRIORITY[item.priority],
            parent_id=by_ref[parent_ref].id if parent_ref else None,
        )
        if isinstance(item, PlanTask):
            task.assigned_agent = item.skill
        by_ref[item.ref] = task
    added = skipped = 0
    for _, item, _ in work_plan.items():
        for dep in item.depends_on:
            try:
                await task_svc.add_dependency(
                    s, actor, by_ref[item.ref], by_ref[dep].id, DependencyRelation.BLOCKS
                )
                await s.flush()
                added += 1
            except AppError as exc:  # validated already; keep going if the platform's rules are stricter
                log.warning("plan_dependency_skipped", ref=item.ref, depends_on=dep, reason=str(exc))
                skipped += 1
    return len(by_ref), added, skipped


async def done(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    """Architecture approved: the project moves to development. With the development stage enabled the run
    continues with stages 8-11 (app/workflows/development.py); otherwise it ends here."""
    deps = runtime.context
    project_id, _ = _ids(state)
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "done")
        project = await s.get(Project, project_id, with_for_update=True)
        assert project is not None
        await _set_project_status(s, project, ProjectStatus.DEVELOPMENT, SYSTEM)
    if deps.settings.development_stage_enabled:
        return {"dev": True}
    return {"dev": False, "outcome": "architecture_approved"}


def route_after_done(state: LifecycleState) -> str:
    return "repo" if state.get("dev") else END


def build_lifecycle_graph() -> StateGraph[LifecycleState, WorkflowDeps, LifecycleState, LifecycleState]:
    g: StateGraph[LifecycleState, WorkflowDeps, LifecycleState, LifecycleState] = StateGraph(
        LifecycleState, context_schema=WorkflowDeps
    )
    g.add_node("intake", intake)
    g.add_node("analyze", analyze, retry_policy=AGENT_RETRY)
    g.add_node("srs", srs, retry_policy=AGENT_RETRY)
    g.add_node("srs_approval", srs_approval)
    g.add_node("op_project", op_project)
    g.add_node("plan", plan, retry_policy=AGENT_RETRY)
    g.add_node("done", done)
    g.add_edge(START, "intake")
    g.add_edge("intake", "analyze")
    g.add_edge("analyze", "srs")
    g.add_edge("srs", "srs_approval")
    g.add_conditional_edges("srs_approval", route_after_approval, ["op_project", "srs", END])
    g.add_edge("op_project", "plan")
    from app.workflows.design import DESIGN_STEPS, add_design_stages, add_halt
    from app.workflows.development import add_development_stages
    from app.workflows.quality import add_quality_stages

    add_design_stages(g, after="plan", done="done")
    dev_steps = add_development_stages(g)
    qa_steps = add_quality_stages(g)
    g.add_conditional_edges("done", route_after_done, ["repo", END])
    add_halt(g, [*DESIGN_STEPS, *dev_steps, *qa_steps])
    return g
