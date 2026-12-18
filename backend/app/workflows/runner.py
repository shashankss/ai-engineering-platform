"""Runs a claimed workflow run to its next stop: interrupt (approval), completion, or failure.

The dispatcher (worker cron) moves `queued` runs to `running`; `run()` holds a Redis lock for the thread so a
run is never executed twice concurrently, then:
- resumes with `Command(resume=payload)` after a human decision,
- continues from the last checkpoint after a failure or a worker crash (input None),
- or starts the graph fresh.
"""

from __future__ import annotations

import uuid
from typing import Any

import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command

from app.core.locks import exclusive
from app.domain.enums import CIStatus, WorkflowStatus
from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.persistence.base import utcnow
from app.persistence.models import A2ATask, PullRequest, WorkflowRun
from app.services.delegation import TERMINAL
from app.workflows.lifecycle import WorkflowDeps, build_lifecycle_graph

log = structlog.get_logger(__name__)
LOCK_TTL_SECONDS = 3600


def lock_name(run_id: uuid.UUID | str) -> str:
    return f"workflow:{run_id}"


class WorkflowRunner:
    def __init__(self, deps: WorkflowDeps, checkpointer: BaseCheckpointSaver[str], redis: Any) -> None:
        self.deps = deps
        self.redis = redis
        self.graph = build_lifecycle_graph().compile(checkpointer=checkpointer)

    async def run(self, run_id: uuid.UUID) -> str:
        async with exclusive(self.redis, lock_name(run_id), LOCK_TTL_SECONDS) as acquired:
            if not acquired:
                return "locked"
            return await self._run(run_id)

    async def _run(self, run_id: uuid.UUID) -> str:
        sm = self.deps.sessionmaker
        async with sm() as s, s.begin():
            run = await s.get(WorkflowRun, run_id, with_for_update=True)
            if run is None or run.status != WorkflowStatus.RUNNING:
                return "not-claimed"
            run.attempts += 1
            run.started_at = run.started_at or utcnow()
            run.error = None
            resume = run.resume_payload
            run.resume_payload = None
            run.pending_interrupt = None
            thread_id, project_id = run.thread_id, run.project_id
        config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        bound = log.bind(run_id=str(run_id), project_id=str(project_id))

        snapshot = await self.graph.aget_state(config)  # type: ignore[arg-type]
        graph_input: Any
        if resume is not None:
            graph_input = Command(resume=resume)
        elif snapshot.next:
            graph_input = None  # continue from the last checkpoint
        elif snapshot.values:
            graph_input = None  # already finished; fall through to completion bookkeeping
        else:
            graph_input = {"project_id": str(project_id), "run_id": str(run_id)}

        try:
            if graph_input is not None or snapshot.next:
                await self.graph.ainvoke(graph_input, config, context=self.deps)  # type: ignore[call-overload]
        except Exception as exc:
            bound.warning("workflow_failed", error=type(exc).__name__)
            await self._finish(run_id, WorkflowStatus.FAILED, error=f"{type(exc).__name__}: {exc}"[:4000])
            return "failed"

        snapshot = await self.graph.aget_state(config)  # type: ignore[arg-type]
        if snapshot.interrupts:
            payload = snapshot.interrupts[0].value
            node = snapshot.next[0] if snapshot.next else None
            await self._finish(
                run_id,
                WorkflowStatus.INTERRUPTED,
                pending=payload if isinstance(payload, dict) else {"value": payload},
                node=node,
            )
            bound.info("workflow_interrupted", node=node)
            return "interrupted"
        if snapshot.next:  # should not happen without an interrupt; leave it to run again
            await self._finish(run_id, WorkflowStatus.QUEUED)
            return "queued"
        outcome = str(snapshot.values.get("outcome") or "completed")
        await self._finish(run_id, WorkflowStatus.COMPLETED, outcome=outcome)
        bound.info("workflow_completed", outcome=outcome)
        return "completed"

    async def _finish(
        self,
        run_id: uuid.UUID,
        status: WorkflowStatus,
        *,
        error: str | None = None,
        pending: dict[str, Any] | None = None,
        node: str | None = None,
        outcome: str | None = None,
    ) -> None:
        async with self.deps.sessionmaker() as s, s.begin():
            run = await s.get(WorkflowRun, run_id, with_for_update=True)
            assert run is not None
            run.status = status
            run.error = error
            run.pending_interrupt = pending
            if node:
                run.current_node = node
            if outcome:
                run.outcome = outcome
            if status in (WorkflowStatus.COMPLETED, WorkflowStatus.FAILED):
                run.finished_at = utcnow()
            if status == WorkflowStatus.INTERRUPTED and pending and pending.get("kind") == "a2a":
                # The agent may have called back before we got here: don't wait for a callback that came.
                # Lock the task row: complete() locks it too, so either it committed first (we see the
                # terminal state here) or it waits for us and then finds this run interrupted.
                a2a = await s.get(A2ATask, uuid.UUID(str(pending["a2a_task_id"])), with_for_update=True)
                if a2a is not None and a2a.state in TERMINAL:
                    run.status = WorkflowStatus.QUEUED
                    run.resume_payload = {"a2a_task_id": str(a2a.id), "state": a2a.state.value}
            if status == WorkflowStatus.INTERRUPTED and pending and pending.get("kind") == "ci":
                # CI may have finished between the node's check and this interrupt being recorded.
                pr_id = uuid.UUID(str(pending["pull_request_id"]))
                pr = await s.get(PullRequest, pr_id, with_for_update=True)
                if pr is not None and pr.ci_status != CIStatus.PENDING:
                    run.status = WorkflowStatus.QUEUED
                    run.resume_payload = {"pull_request_id": str(pr.id), "ci_status": pr.ci_status.value}
            event = {
                WorkflowStatus.FAILED: "workflow.failed",
                WorkflowStatus.INTERRUPTED: "workflow.interrupted",
                WorkflowStatus.COMPLETED: "workflow.completed",
            }.get(status)
            if event:
                data: dict[str, Any] = {"node": run.current_node}
                if error:
                    data["error"] = error[:500]
                if pending:
                    data["waiting_for"] = pending
                if outcome:
                    data["outcome"] = outcome
                record_event(
                    s,
                    event_type=event,
                    actor=SYSTEM,
                    entity_type="workflow_run",
                    entity_id=run.id,
                    project_id=run.project_id,
                    data=data,
                )
