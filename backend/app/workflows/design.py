"""Lifecycle stages 5-7: architecture by the Engineering Agent, Supervisor validation, human approval.

    plan → arch → schema → api → validate ─accept/limit→ arch_approval ─approve→ done
             ↑                       │ revise                 │ request_changes   │ reject → END (blocked)
             └───────────────────────┴────────────────────────┘
    (revise ≤ ARCH_MAX_AUTO_REVISIONS; request_changes ≤ ARCH_MAX_REVISIONS)

Each agent call is an asynchronous A2A delegation split into two nodes:
- `<step>`       submits the task (idempotent per run/step/revision; replay finds the live task)
- `<step>_wait`  collects the result, or `interrupt()`s until the agent's push callback (or the reconciler)
                 completes the task and re-queues the run. Retries route back to `<step>`, so every wait is a
                 fresh node execution with its own interrupt.
A permanent failure routes to `halt`, which fails the run; when a person retries the run, `halt` sends it back
to the failed step instead of failing again.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from aiep_contracts.engineering import SKILL_API, SKILL_ARCH_VALIDATE, SKILL_ARCHITECTURE, SKILL_SCHEMA
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.core.errors import AppError
from app.domain.enums import ActorType, ApprovalDecision, ApprovalType, ArtifactKind, ProjectStatus
from app.domain.principal import SYSTEM, Principal
from app.persistence.base import utcnow
from app.persistence.models import Artifact, Project, WorkflowRun
from app.services import approvals as approval_svc
from app.services import delegation
from app.services.artifacts import read_json, save_json_artifact
from app.services.executions import SkillFailed, SkillOutcome
from app.workflows.lifecycle import (
    LifecycleState,
    WorkflowDeps,
    _block_project,
    _enter,
    _ids,
    _mark,
    _set_project_status,
)

MAX_STEP_ATTEMPTS = 3
Inputs = Callable[[WorkflowDeps, LifecycleState], Awaitable[dict[str, Any]]]
Save = Callable[[WorkflowDeps, LifecycleState, SkillOutcome, uuid.UUID], Awaitable[LifecycleState]]
KeyOf = Callable[[LifecycleState], str]
# Inputs that need the new execution's id (e.g. a tool token bound to it): built per submit.
Bind = Callable[[WorkflowDeps, LifecycleState], Awaitable[Callable[[uuid.UUID], dict[str, Any]]]]
TaskOf = Callable[[LifecycleState], uuid.UUID | None]


class DelegationFailed(Exception):
    pass


class AgentStillRunning(Exception):
    pass


def _step(state: LifecycleState, name: str) -> dict[str, Any]:
    return dict((state.get("steps") or {}).get(name) or {})


def _with_step(state: LifecycleState, name: str, **values: Any) -> dict[str, dict[str, Any]]:
    steps = dict(state.get("steps") or {})
    steps[name] = {**_step(state, name), **values}
    return steps


async def _run_attempts(deps: WorkflowDeps, state: LifecycleState) -> int:
    async with deps.sessionmaker() as s:
        run = await s.get(WorkflowRun, uuid.UUID(state["run_id"]))
        return run.attempts if run else 0


def delegated_step(
    name: str,
    skill: str,
    inputs: Inputs,
    save: Save,
    *,
    key_of: KeyOf | None = None,
    bind: Bind | None = None,
    task_of: TaskOf | None = None,
) -> tuple[Any, Any]:
    async def submit(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
        deps = runtime.context
        project_id, run_id = _ids(state)
        await _mark(deps, state, name)
        # A failed task releases its key (collect), so a retry under the same key submits a fresh task.
        key = key_of(state) if key_of else f"{run_id}:{name}:{state.get('arch_revision', 0)}"
        for _ in range(1000):  # each pass that finds the agent full waits for a slot (one interrupt per pass)
            try:
                a2a_id = await delegation.submit(
                    deps.sessionmaker,
                    deps.agents,
                    project_id=project_id,
                    skill=skill,
                    inputs=await inputs(deps, state),
                    workflow_node=name,
                    key=key,
                    callback_base_url=deps.settings.platform_internal_url,
                    breakers=deps.breakers(),
                    task_id=task_of(state) if task_of else None,
                    bind_inputs=await bind(deps, state) if bind else None,
                    max_inflight=deps.settings.agent_max_inflight,
                )
                break
            except delegation.AgentBusy as busy:
                interrupt(
                    {
                        "kind": "agent_busy",
                        "agent": busy.agent,
                        "skill": skill,
                        "node": name,
                        "since": utcnow().isoformat(),
                    }
                )
        else:  # pragma: no cover
            raise AgentStillRunning(f"{skill}: no free slot on the agent")
        return {"steps": _with_step(state, name, a2a_task_id=str(a2a_id), status="submitted")}

    async def wait(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
        deps = runtime.context
        a2a_id = uuid.UUID(_step(state, name)["a2a_task_id"])
        attempt = int(_step(state, name).get("attempt") or 1)
        try:
            out = await delegation.collect(deps.sessionmaker, a2a_id)
            if out is None:
                interrupt({"kind": "a2a", "a2a_task_id": str(a2a_id), "skill": skill, "node": name})
                out = await delegation.collect(deps.sessionmaker, a2a_id)
                if out is None:
                    raise AgentStillRunning(f"{skill} task {a2a_id} is not finished")
        except SkillFailed as exc:
            if exc.retryable and attempt < MAX_STEP_ATTEMPTS:
                return {"steps": _with_step(state, name, status="retry", attempt=attempt + 1)}
            return {
                "steps": _with_step(state, name, status="failed"),
                "halt": {
                    "node": name,
                    "error": f"{exc.error_class}: {exc.message}"[:2000],
                    "run_attempt": await _run_attempts(deps, state),
                },
            }
        updates = await save(deps, state, out, a2a_id)
        return {**updates, "steps": _with_step(state, name, status="done", attempt=1)}

    return submit, wait


async def halt(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    info = state.get("halt") or {}
    node = str(info.get("node") or "")
    if int(info.get("run_attempt") or 0) == await _run_attempts(runtime.context, state):
        raise DelegationFailed(f"{node}: {info.get('error')}")
    # A person retried the failed run: go back to the step that failed, with a fresh attempt budget.
    return {"halt": None, "steps": _with_step(state, node, status="retry", attempt=1)}


# --------------------------------------------------------------------------- inputs and results


async def _plan_summary(deps: WorkflowDeps, state: LifecycleState) -> str:
    if not state.get("plan_artifact_id"):
        return ""
    async with deps.sessionmaker() as s:
        art = await s.get(Artifact, uuid.UUID(state["plan_artifact_id"]))
    if art is None:
        return ""
    plan = (await read_json(deps.store, art)).get("plan") or {}
    lines: list[str] = []
    for e in plan.get("epics", []):
        lines.append(f"{e['ref']} {e['title']}")
        for st in e.get("stories", []):
            lines.append(f"  {st['ref']} {st['title']}")
            lines.extend(f"    {t['ref']} {t['title']}" for t in st.get("tasks", []))
    return "\n".join(lines)[:20_000]


def _revising(state: LifecycleState) -> bool:
    return bool(state.get("arch_feedback"))


async def arch_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    inputs: dict[str, Any] = {"srs": state["srs"], "plan_summary": await _plan_summary(deps, state)}
    if _revising(state) and state.get("arch"):
        inputs["previous"] = state["arch"]
        inputs["feedback"] = state["arch_feedback"]
    return inputs


def _design_inputs(previous_key: str) -> Inputs:
    async def build(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
        inputs: dict[str, Any] = {"srs": state["srs"], "architecture": state["arch"]}
        if _revising(state) and state.get(previous_key):
            inputs["previous"] = state[previous_key]  # type: ignore[literal-required]
            inputs["feedback"] = state["arch_feedback"]
        return inputs

    return build


async def validate_inputs(deps: WorkflowDeps, state: LifecycleState) -> dict[str, Any]:
    return {
        "srs": state["srs"],
        "architecture": state["arch"],
        "schema_design": state.get("schema_design"),
        "api_design": state.get("api_design"),
    }


def _saver(kind: ArtifactKind, label: str, key: str, id_key: str) -> Save:
    async def save(
        deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
    ) -> LifecycleState:
        project_id, _ = _ids(state)
        revision = int(state.get("arch_revision") or 0) + 1
        async with deps.sessionmaker() as s, s.begin():
            art = await save_json_artifact(
                s,
                deps.store,
                project_id=project_id,
                kind=kind,
                name=f"{label} (revision {revision})",
                payload={key: out.output, "revision": revision, "prompt_version": out.prompt_version},
                actor=Principal(ActorType.AGENT, out.agent_name),
                extra={"execution_id": str(out.execution_id), "revision": revision},
                a2a_task_id=a2a_id,
            )
            if kind == ArtifactKind.ARCHITECTURE:
                project = await s.get(Project, project_id, with_for_update=True)
                assert project is not None
                await _set_project_status(
                    s, project, ProjectStatus.ARCHITECTURE, Principal(ActorType.AGENT, out.agent_name)
                )
        updates: dict[str, Any] = {key: out.output, id_key: str(art.id)}
        return updates  # type: ignore[return-value]

    return save


def _findings_text(review: dict[str, Any]) -> str:
    lines = [str(review.get("summary") or "")]
    for f in review.get("findings") or []:
        lines.append(
            f"- [{f.get('severity')}] {f.get('area')}: {f.get('description')} -> {f.get('suggestion') or ''}"
        )
    missing = [k for k, v in (review.get("requirement_coverage") or {}).items() if v != "covered"]
    if missing:
        lines.append("Not fully covered: " + ", ".join(missing))
    return "\n".join(lines)


async def save_review(
    deps: WorkflowDeps, state: LifecycleState, out: SkillOutcome, a2a_id: uuid.UUID
) -> LifecycleState:
    updates = await _saver(
        ArtifactKind.REVIEW, "Supervisor architecture review", "review", "review_artifact_id"
    )(deps, state, out, a2a_id)
    auto = int(state.get("arch_auto_revisions") or 0)
    if out.output.get("verdict") == "revise" and auto < deps.settings.arch_max_auto_revisions:
        return {
            **updates,
            "arch_next": "arch",
            "arch_feedback": "Supervisor review findings:\n" + _findings_text(out.output),
            "arch_auto_revisions": auto + 1,
            "arch_revision": int(state.get("arch_revision") or 0) + 1,
        }
    return {**updates, "arch_next": "arch_approval"}


# --------------------------------------------------------------------------- approval (stage 7)


async def arch_approval(state: LifecycleState, runtime: Runtime[WorkflowDeps]) -> LifecycleState:
    deps = runtime.context
    project_id, run_id = _ids(state)
    review = state.get("review") or {}
    if not deps.settings.arch_approval_required:
        await _mark(deps, state, "arch_approval")
        return {"decision": ApprovalDecision.APPROVE.value, "arch_feedback": None}
    subject = ":".join(
        str(state.get(k) or "") for k in ("arch_artifact_id", "schema_artifact_id", "api_artifact_id")
    )
    async with deps.sessionmaker() as s, s.begin():
        await _enter(s, state, "arch_approval")
        approval = await approval_svc.ensure_pending(
            s,
            project_id=project_id,
            workflow_run_id=run_id,
            type_=ApprovalType.ARCHITECTURE,
            subject_key=subject,
            context={
                "architecture_artifact_id": state.get("arch_artifact_id"),
                "schema_artifact_id": state.get("schema_artifact_id"),
                "api_artifact_id": state.get("api_artifact_id"),
                "review_artifact_id": state.get("review_artifact_id"),
                "srs_artifact_id": state.get("srs_artifact_id"),
                "revision": int(state.get("arch_revision") or 0) + 1,
                "supervisor_verdict": review.get("verdict"),
                "findings": len(review.get("findings") or []),
                "revisions_left": max(
                    0, deps.settings.arch_max_revisions - int(state.get("arch_human_revisions") or 0)
                ),
            },
            requested_by="supervisor-agent",
            actor=Principal(ActorType.AGENT, "supervisor-agent"),
        )
        approval_id = str(approval.id)

    answer: dict[str, Any] = interrupt(
        {"kind": "approval", "approval_id": approval_id, "type": "architecture"}
    )
    if answer.get("approval_id") != approval_id:
        raise AppError("resume payload does not match the pending approval")
    if answer.get("decision") == approval_svc.EXPIRED:
        async with deps.sessionmaker() as s, s.begin():
            await _block_project(s, project_id, SYSTEM, "architecture_approval_expired")
        return {"decision": "expired", "outcome": "architecture_approval_expired"}
    decision = ApprovalDecision(answer["decision"])
    who = Principal(ActorType.USER, str(answer.get("decided_by") or "unknown"))
    if decision == ApprovalDecision.APPROVE:
        return {"decision": decision.value, "arch_feedback": None}
    if decision == ApprovalDecision.REQUEST_CHANGES:
        human = int(state.get("arch_human_revisions") or 0)
        if human >= deps.settings.arch_max_revisions:
            async with deps.sessionmaker() as s, s.begin():
                await _block_project(s, project_id, who, "architecture_revision_limit")
            return {"decision": decision.value, "outcome": "architecture_revision_limit"}
        return {
            "decision": decision.value,
            "arch_feedback": "Architect review comments:\n" + str(answer.get("comment") or ""),
            "arch_human_revisions": human + 1,
            "arch_revision": int(state.get("arch_revision") or 0) + 1,
        }
    async with deps.sessionmaker() as s, s.begin():
        await _block_project(s, project_id, who, "architecture_rejected")
    return {"decision": decision.value, "outcome": "architecture_rejected"}


# --------------------------------------------------------------------------- wiring


STEPS: list[tuple[str, str, Inputs, Save]] = [
    (
        "arch",
        SKILL_ARCHITECTURE,
        arch_inputs,
        _saver(ArtifactKind.ARCHITECTURE, "Architecture", "arch", "arch_artifact_id"),
    ),
    (
        "schema",
        SKILL_SCHEMA,
        _design_inputs("schema_design"),
        _saver(ArtifactKind.SCHEMA, "Data model", "schema_design", "schema_artifact_id"),
    ),
    (
        "api",
        SKILL_API,
        _design_inputs("api_design"),
        _saver(ArtifactKind.API_SPEC, "API design", "api_design", "api_artifact_id"),
    ),
    ("validate", SKILL_ARCH_VALIDATE, validate_inputs, save_review),
]
NEXT = {"arch": "schema", "schema": "api", "api": "validate"}


def _route_wait(name: str) -> Callable[[LifecycleState], str]:
    def route(state: LifecycleState) -> str:
        status = _step(state, name).get("status")
        if status == "retry":
            return name
        if status == "failed":
            return "halt"
        if name == "validate":
            return str(state.get("arch_next") or "arch_approval")
        return NEXT[name]

    return route


def _route_after_arch_approval(done: str) -> Callable[[LifecycleState], str]:
    def route(state: LifecycleState) -> str:
        if state.get("outcome"):
            return END
        return done if state.get("decision") == ApprovalDecision.APPROVE.value else "arch"

    return route


def _route_halt(state: LifecycleState) -> str:
    # halt either raised (run failed) or cleared itself after a person's retry: resume the failed step.
    steps = state.get("steps") or {}
    for name, info in steps.items():
        if info.get("status") == "retry":
            return name
    return END


DESIGN_STEPS = ["arch", "schema", "api", "validate"]


def add_halt(g: StateGraph[Any, Any, Any, Any], steps: list[str]) -> None:
    """One `halt` node for every delegated step: fails the run, or resumes the failed step after a retry."""
    g.add_node("halt", halt)
    g.add_conditional_edges("halt", _route_halt, [*steps, END])


def add_design_stages(g: StateGraph[Any, Any, Any, Any], *, after: str, done: str) -> None:
    targets = {"arch", "schema", "api", "validate", "arch_approval", "halt"}
    for name, skill, inputs, save in STEPS:
        submit, wait = delegated_step(name, skill, inputs, save)
        g.add_node(name, submit)
        g.add_node(f"{name}_wait", wait)
        g.add_edge(name, f"{name}_wait")
        g.add_conditional_edges(f"{name}_wait", _route_wait(name), sorted(targets | set(NEXT.values())))
    g.add_node("arch_approval", arch_approval)
    g.add_edge(after, "arch")
    g.add_conditional_edges("arch_approval", _route_after_arch_approval(done), [done, "arch", END])
