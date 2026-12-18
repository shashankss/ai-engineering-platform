"""Asynchronous A2A delegation (Phase 4).

    submit()   → execution + a2a_tasks row (idempotent per workflow step key), non-blocking message/send
                 with a push-notification config pointing at our callback endpoint (per-task token; only
                 its hash is kept)
    complete() → called by the callback endpoint or the reconciler with the terminal Task: records the outcome
                 (costs, A2A trail, events) and re-queues the workflow run waiting for it, in one transaction
    collect()  → what the workflow node reads after it is resumed

Nothing about a running delegation lives in worker memory, so a worker restart mid-task loses nothing: the run
stays `interrupted` until the agent's callback (or the reconciler's tasks/get) completes the task.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import structlog
from aiep_contracts.a2a import (
    DataPart,
    Message,
    PushNotificationConfig,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from aiep_contracts.skills import SKILL_FAILURE_KEY, SkillConstraints, SkillFailure, SkillRequest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.circuit import CircuitBreaker
from app.domain.enums import A2ATaskState, ExecutionStatus, MessageDirection, WorkflowStatus
from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.integrations.a2a.port import AgentClient, AgentClientError
from app.persistence.base import utcnow
from app.persistence.models import A2AMessage, A2ATask, AgentDefinition, AgentExecution, WorkflowRun
from app.services.agents import a2a_endpoint, resolve_agent
from app.services.executions import SkillFailed, SkillOutcome, finish_in, parse_task
from app.services.llm_usage import remaining_budget

log = structlog.get_logger(__name__)

TERMINAL = (A2ATaskState.COMPLETED, A2ATaskState.FAILED, A2ATaskState.CANCELED, A2ATaskState.REJECTED)
CALLBACK_PATH = "/api/v1/internal/a2a/callbacks/{a2a_task_id}"
BreakerFactory = Callable[[str], CircuitBreaker]
ACTIVE = (ExecutionStatus.RUNNING, ExecutionStatus.WAITING)


class AgentBusy(Exception):
    """The agent already works on its maximum number of delegated tasks; the step waits for a free slot."""

    def __init__(self, agent: str) -> None:
        super().__init__(f"{agent} is at its concurrency limit")
        self.agent = agent


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify_token(a2a: A2ATask, presented: str | None) -> bool:
    if not presented or not a2a.callback_token_hash:
        return False
    return hmac.compare_digest(token_hash(presented), a2a.callback_token_hash)


async def submit(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: AgentClient,
    *,
    project_id: uuid.UUID,
    skill: str,
    inputs: dict[str, Any],
    workflow_node: str,
    key: str,
    callback_base_url: str,
    instruction: str = "",
    breakers: BreakerFactory | None = None,
    task_id: uuid.UUID | None = None,
    bind_inputs: Callable[[uuid.UUID], dict[str, Any]] | None = None,
    max_inflight: int = 0,
) -> uuid.UUID:
    """Start the agent task for this workflow step unless one is live for `key`. Returns a2a_tasks.id.

    `bind_inputs(execution_id)` adds inputs that depend on the new execution (e.g. a tool token bound to it).
    Only input *names* are stored in the A2A trail, never values."""
    async with sessionmaker() as s:
        existing = await s.scalar(select(A2ATask.id).where(A2ATask.idempotency_key == key))
        if existing is not None:
            return existing

    token = secrets.token_urlsafe(32)
    async with sessionmaker() as s, s.begin():
        remaining = await remaining_budget(s, project_id)  # raises BudgetExceeded
        agent = await resolve_agent(s, skill)
        if max_inflight > 0:
            # Serialise the check per agent (row lock), so two workers can't both take the last slot.
            await s.get(AgentDefinition, agent.id, with_for_update=True)
            active = int(
                await s.scalar(
                    select(func.count())
                    .select_from(AgentExecution)
                    .where(AgentExecution.agent_id == agent.id, AgentExecution.status.in_(ACTIVE))
                )
                or 0
            )
            if active >= max_inflight:
                raise AgentBusy(agent.name)
        endpoint = a2a_endpoint(agent)
        attempt = 1 + int(
            await s.scalar(
                select(func.count())
                .select_from(AgentExecution)
                .where(
                    AgentExecution.project_id == project_id,
                    AgentExecution.workflow_node == workflow_node,
                    AgentExecution.skill == skill,
                )
            )
            or 0
        )
        now = utcnow()
        ex = AgentExecution(
            project_id=project_id,
            task_id=task_id,
            agent_id=agent.id,
            skill=skill,
            workflow_node=workflow_node,
            status=ExecutionStatus.WAITING,
            attempt=attempt,
            model=agent.default_model,
            started_at=now,
        )
        s.add(ex)
        await s.flush()
        if bind_inputs is not None:
            inputs = {**inputs, **bind_inputs(ex.id)}
        message_id = str(uuid.uuid4())
        a2a = A2ATask(
            execution_id=ex.id,
            remote_task_id=f"pending:{message_id}",
            context_id=str(project_id),
            agent_url=endpoint,
            state=A2ATaskState.SUBMITTED,
            callback_token_hash=token_hash(token),
            idempotency_key=key,
            last_event_at=now,
        )
        s.add(a2a)
        await s.flush()
        s.add(
            A2AMessage(
                a2a_task_id=a2a.id,
                message_id=message_id,
                direction=MessageDirection.OUTBOUND,
                role="user",
                parts_summary={"skill": skill, "input_keys": sorted(inputs), "async": True},
            )
        )
        record_event(
            s,
            event_type="agent.execution.started",
            actor=SYSTEM,
            entity_type="agent_execution",
            entity_id=ex.id,
            project_id=project_id,
            data={"skill": skill, "agent": agent.name, "attempt": attempt, "workflow_node": workflow_node},
        )
        record_event(
            s,
            event_type="a2a.task.submitted",
            actor=SYSTEM,
            entity_type="a2a_task",
            entity_id=a2a.id,
            project_id=project_id,
            data={"agent": agent.name, "skill": skill, "async": True},
        )
        a2a_id, execution_id, agent_name = a2a.id, ex.id, agent.name

    request = SkillRequest(
        skill=skill,
        project_id=project_id,
        task_ref=task_id,
        execution_id=execution_id,
        inputs=inputs,
        constraints=SkillConstraints(max_cost_usd=remaining),
    )
    push = PushNotificationConfig(
        url=callback_base_url.rstrip("/") + CALLBACK_PATH.format(a2a_task_id=a2a_id), token=token
    )
    breaker = breakers(agent_name) if breakers else None
    if breaker is not None and not await breaker.allow():
        await complete(
            sessionmaker,
            a2a_id,
            _failed_task(a2a_id, skill, "CircuitOpen", f"{agent_name} circuit open", True),
        )
        return a2a_id
    try:
        task = await client.send(
            endpoint, request, message_id=message_id, instruction=instruction, blocking=False, push=push
        )
    except AgentClientError as exc:
        if breaker is not None:
            await breaker.record_failure()
        log.warning("delegation_send_failed", skill=skill, error=str(exc))
        await complete(
            sessionmaker, a2a_id, _failed_task(a2a_id, skill, "AgentUnavailable", str(exc), exc.retryable)
        )
        return a2a_id
    if breaker is not None:
        await breaker.record_success()
    async with sessionmaker() as s, s.begin():
        row = await s.get(A2ATask, a2a_id, with_for_update=True)
        assert row is not None
        if row.state not in TERMINAL:  # the callback may already have completed it
            row.remote_task_id = task.id
            row.context_id = task.context_id
            if not task.status.state.terminal:  # terminal states are recorded by complete() below
                row.state = _STATE.get(task.status.state, A2ATaskState.WORKING)
            row.last_event_at = utcnow()
    if task.status.state.terminal:  # the agent finished before answering (or rejected the task)
        await complete(sessionmaker, a2a_id, task)
    return a2a_id


_STATE = {
    TaskState.SUBMITTED: A2ATaskState.SUBMITTED,
    TaskState.WORKING: A2ATaskState.WORKING,
    TaskState.INPUT_REQUIRED: A2ATaskState.INPUT_REQUIRED,
    TaskState.COMPLETED: A2ATaskState.COMPLETED,
    TaskState.CANCELED: A2ATaskState.CANCELED,
    TaskState.FAILED: A2ATaskState.FAILED,
    TaskState.REJECTED: A2ATaskState.REJECTED,
}


def _failed_task(a2a_id: uuid.UUID, skill: str, error_class: str, message: str, retryable: bool) -> Task:
    failure = SkillFailure(skill=skill, error_class=error_class, message=message, retryable=retryable)
    msg = Message(
        message_id=f"local-{uuid.uuid4()}",
        role="agent",
        parts=[TextPart(text=message), DataPart(data={SKILL_FAILURE_KEY: failure.model_dump(mode="json")})],
    )
    return Task(
        id=f"local-{a2a_id}", context_id="local", status=TaskStatus(state=TaskState.FAILED, message=msg)
    )


async def complete(sessionmaker: async_sessionmaker[AsyncSession], a2a_id: uuid.UUID, task: Task) -> bool:
    """Record a terminal task once. Returns False if it was already terminal (duplicate callback) or is not
    terminal yet. Re-queues the workflow run that is waiting for this task."""
    if not task.status.state.terminal:
        async with sessionmaker() as s, s.begin():
            row = await s.get(A2ATask, a2a_id, with_for_update=True)
            if row is not None and row.state not in TERMINAL:
                row.state = _STATE.get(task.status.state, row.state)
                row.last_event_at = utcnow()
        return False
    async with sessionmaker() as s, s.begin():
        row = await s.get(A2ATask, a2a_id, with_for_update=True)
        if row is None or row.state in TERMINAL:
            return False
        ex = await s.get(AgentExecution, row.execution_id)
        assert ex is not None
        result, failure = parse_task(task, ex.skill)
        usage = result.usage if result else failure.usage if failure else []
        ok = result is not None and task.status.state == TaskState.COMPLETED
        if not ok and failure is None:
            failure = SkillFailure(
                skill=ex.skill,
                error_class="AgentFailed",
                message=f"agent task ended {task.status.state.value}",
            )
        await finish_in(
            s,
            row.execution_id,
            row.id,
            task,
            usage,
            None if ok else failure.error_class if failure else "AgentFailed",
            None if ok else failure.message if failure else None,
        )
        row.result = task.wire()
        await _resume_waiting_run(s, row)
        agent = await s.get(AgentDefinition, ex.agent_id)
        if agent is not None:
            await wake_busy(s, agent.name, slots=1)
    log.info("delegation_completed", a2a_task_id=str(a2a_id), state=task.status.state.value)
    return True


async def _resume_waiting_run(s: AsyncSession, row: A2ATask) -> None:
    runs = (
        await s.scalars(
            select(WorkflowRun).where(WorkflowRun.status == WorkflowStatus.INTERRUPTED).with_for_update()
        )
    ).all()
    for run in runs:
        if (run.pending_interrupt or {}).get("a2a_task_id") == str(row.id):
            run.status = WorkflowStatus.QUEUED
            run.resume_payload = {"a2a_task_id": str(row.id), "state": row.state.value}
            record_event(
                s,
                event_type="workflow.resumed",
                actor=SYSTEM,
                entity_type="workflow_run",
                entity_id=run.id,
                project_id=run.project_id,
                data={"reason": "a2a_task_completed", "a2a_task_id": str(row.id), "state": row.state.value},
            )


async def wake_busy(s: AsyncSession, agent: str, *, slots: int) -> int:
    """Re-queue the runs waiting longest for a free slot on `agent` (first come, first served across
    projects)."""
    if slots <= 0:
        return 0
    runs = (
        await s.scalars(
            select(WorkflowRun).where(WorkflowRun.status == WorkflowStatus.INTERRUPTED).with_for_update()
        )
    ).all()
    waiting = sorted(
        (
            r
            for r in runs
            if (r.pending_interrupt or {}).get("kind") == "agent_busy"
            and (r.pending_interrupt or {}).get("agent") == agent
        ),
        key=lambda r: str((r.pending_interrupt or {}).get("since") or ""),
    )
    for run in waiting[:slots]:
        run.status = WorkflowStatus.QUEUED
        run.resume_payload = {"agent_free": agent}
        record_event(
            s,
            event_type="workflow.resumed",
            actor=SYSTEM,
            entity_type="workflow_run",
            entity_id=run.id,
            project_id=run.project_id,
            data={"reason": "agent_slot_free", "agent": agent},
        )
    return len(waiting[:slots])


async def wake_all_free(sessionmaker: async_sessionmaker[AsyncSession], max_inflight: int) -> int:
    """Safety net (worker cron): wake waiting runs for every agent that has free slots."""
    if max_inflight <= 0:
        return 0
    woken = 0
    async with sessionmaker() as s, s.begin():
        agents = (await s.scalars(select(AgentDefinition))).all()
        for agent in agents:
            active = int(
                await s.scalar(
                    select(func.count())
                    .select_from(AgentExecution)
                    .where(AgentExecution.agent_id == agent.id, AgentExecution.status.in_(ACTIVE))
                )
                or 0
            )
            woken += await wake_busy(s, agent.name, slots=max_inflight - active)
    return woken


async def collect(sessionmaker: async_sessionmaker[AsyncSession], a2a_id: uuid.UUID) -> SkillOutcome | None:
    """The skill outcome once the task is terminal; None while it runs.

    A failed task is superseded (its key is released) before SkillFailed is raised, so the node's retry
    submits a fresh task."""
    async with sessionmaker() as s, s.begin():
        row = await s.get(A2ATask, a2a_id, with_for_update=True)
        assert row is not None
        if row.state not in TERMINAL:
            return None
        ex = await s.get(AgentExecution, row.execution_id)
        agent = await s.get(AgentDefinition, ex.agent_id) if ex else None
        assert ex is not None
        task = Task.model_validate(row.result) if row.result else None
        result, failure = parse_task(task, ex.skill) if task else (None, None)
        if row.state == A2ATaskState.COMPLETED and result is not None:
            return SkillOutcome(result.output, result.prompt_version, ex.id, agent.name if agent else "agent")
        row.idempotency_key = None
    f = failure or SkillFailure(
        skill=ex.skill, error_class=ex.error_class or "AgentFailed", message=ex.error_message or ""
    )
    raise SkillFailed(f.error_class, f.message, retryable=f.retryable, execution_id=ex.id)


async def quiet_tasks(session: AsyncSession, older_than_seconds: int) -> list[A2ATask]:
    cutoff = utcnow() - timedelta(seconds=older_than_seconds)
    return list(
        (
            await session.scalars(
                select(A2ATask).where(
                    A2ATask.state.in_(
                        (A2ATaskState.SUBMITTED, A2ATaskState.WORKING, A2ATaskState.INPUT_REQUIRED)
                    ),
                    A2ATask.last_event_at < cutoff,
                    A2ATask.idempotency_key.is_not(None),
                )
            )
        ).all()
    )


async def reconcile(
    sessionmaker: async_sessionmaker[AsyncSession], client: AgentClient, older_than_seconds: int = 30
) -> dict[str, int]:
    """Poll tasks/get for delegations that went quiet (lost callback, agent restart)."""
    counts = {"checked": 0, "completed": 0, "lost": 0}
    async with sessionmaker() as s:
        rows = await quiet_tasks(s, older_than_seconds)
    for row in rows:
        counts["checked"] += 1
        skill = (row.result or {}).get("metadata", {}).get("skill", "") if row.result else ""
        if row.remote_task_id.startswith("pending:"):
            # The send never got an answer (worker died mid-send). The agent may still have the task under our
            # messageId, but without its task id we cannot poll: give up after a grace period.
            if row.last_event_at and row.last_event_at < utcnow() - timedelta(
                seconds=max(300, older_than_seconds)
            ):
                await complete(
                    sessionmaker,
                    row.id,
                    _failed_task(row.id, skill, "AgentTaskLost", "no answer to message/send", True),
                )
                counts["lost"] += 1
            continue
        try:
            task = await client.get_task(row.agent_url, row.remote_task_id)
        except AgentClientError as exc:
            if "not found" in str(exc).lower():  # the agent restarted and forgot the task
                await complete(
                    sessionmaker, row.id, _failed_task(row.id, skill, "AgentTaskLost", str(exc), True)
                )
                counts["lost"] += 1
            continue
        if await complete(sessionmaker, row.id, task):
            counts["completed"] += 1
    return counts
