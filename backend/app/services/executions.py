"""Dispatch a skill to an agent over A2A and record everything about it.

One call = one `agent_executions` row (attempt N for this workflow node), one `a2a_tasks` row with
outbound and
inbound `a2a_messages` summaries (no bodies), the agent-reported LLM usage in `llm_calls`, cost roll-ups, and
`agent.execution.*` / `a2a.task.*` events. The agent call itself happens outside any DB transaction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import structlog
from aiep_contracts.a2a import Task, TaskState
from aiep_contracts.skills import (
    SKILL_FAILURE_KEY,
    SKILL_RESULT_KEY,
    LLMUsage,
    SkillConstraints,
    SkillFailure,
    SkillRequest,
    SkillResult,
)
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.enums import A2ATaskState, ExecutionStatus, MessageDirection
from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.integrations.a2a.port import AgentClient, AgentClientError
from app.persistence.base import utcnow
from app.persistence.models import A2AMessage, A2ATask, AgentExecution
from app.services.agents import a2a_endpoint, resolve_agent
from app.services.llm_usage import record_llm_calls, remaining_budget

log = structlog.get_logger(__name__)

_STATE = {
    TaskState.SUBMITTED: A2ATaskState.SUBMITTED,
    TaskState.WORKING: A2ATaskState.WORKING,
    TaskState.INPUT_REQUIRED: A2ATaskState.INPUT_REQUIRED,
    TaskState.COMPLETED: A2ATaskState.COMPLETED,
    TaskState.CANCELED: A2ATaskState.CANCELED,
    TaskState.FAILED: A2ATaskState.FAILED,
    TaskState.REJECTED: A2ATaskState.REJECTED,
}


class SkillFailed(Exception):
    def __init__(
        self, error_class: str, message: str, *, retryable: bool, execution_id: uuid.UUID | None
    ) -> None:
        super().__init__(f"{error_class}: {message}")
        self.error_class = error_class
        self.message = message
        self.retryable = retryable
        self.execution_id = execution_id


@dataclass(frozen=True)
class SkillOutcome:
    output: dict[str, Any]
    prompt_version: str | None
    execution_id: uuid.UUID
    agent_name: str


async def run_skill(
    sessionmaker: async_sessionmaker[AsyncSession],
    client: AgentClient,
    *,
    project_id: uuid.UUID,
    skill: str,
    inputs: dict[str, Any],
    workflow_node: str,
    task_id: uuid.UUID | None = None,
    instruction: str = "",
) -> SkillOutcome:
    # 1. Record the execution and the outbound message before calling out.
    async with sessionmaker() as s, s.begin():
        remaining = await remaining_budget(s, project_id)  # raises BudgetExceeded
        agent = await resolve_agent(s, skill)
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
            status=ExecutionStatus.RUNNING,
            attempt=attempt,
            model=agent.default_model,
            started_at=now,
        )
        s.add(ex)
        await s.flush()
        message_id = str(uuid.uuid4())
        a2a = A2ATask(
            execution_id=ex.id,
            remote_task_id=f"pending:{message_id}",
            context_id=str(project_id),
            agent_url=endpoint,
            state=A2ATaskState.SUBMITTED,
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
                parts_summary={
                    "skill": skill,
                    "input_keys": sorted(inputs),
                    "instruction": bool(instruction),
                },
            )
        )
        common = {"skill": skill, "agent": agent.name, "attempt": attempt, "workflow_node": workflow_node}
        record_event(
            s,
            event_type="agent.execution.started",
            actor=SYSTEM,
            entity_type="agent_execution",
            entity_id=ex.id,
            project_id=project_id,
            data=common,
        )
        record_event(
            s,
            event_type="a2a.task.submitted",
            actor=SYSTEM,
            entity_type="a2a_task",
            entity_id=a2a.id,
            project_id=project_id,
            data={"agent": agent.name, "skill": skill},
        )
        execution_id, a2a_id, agent_name = ex.id, a2a.id, agent.name

    request = SkillRequest(
        skill=skill,
        project_id=project_id,
        task_ref=task_id,
        execution_id=execution_id,
        inputs=inputs,
        constraints=SkillConstraints(max_cost_usd=remaining),
    )
    bound = log.bind(skill=skill, agent=agent_name, execution_id=str(execution_id))

    # 2. Call the agent (blocking message/send; retried with the same message id on transport errors).
    try:
        task = await client.send(endpoint, request, message_id=message_id, instruction=instruction)
    except AgentClientError as exc:
        bound.warning("agent_call_failed", error=str(exc))
        await _finish(sessionmaker, execution_id, a2a_id, None, [], "AgentUnavailable", str(exc))
        raise SkillFailed(
            "AgentUnavailable", str(exc), retryable=exc.retryable, execution_id=execution_id
        ) from exc

    # 3. Record the outcome and costs.
    result, failure = parse_task(task, skill)
    usage = result.usage if result else failure.usage if failure else []
    if result is not None and task.status.state == TaskState.COMPLETED:
        await _finish(sessionmaker, execution_id, a2a_id, task, usage, None, None)
        bound.info("agent_execution_succeeded", calls=len(usage))
        return SkillOutcome(result.output, result.prompt_version, execution_id, agent_name)
    f = failure or SkillFailure(
        skill=skill, error_class="AgentFailed", message=f"agent task ended in state {task.status.state.value}"
    )
    await _finish(sessionmaker, execution_id, a2a_id, task, usage, f.error_class, f.message)
    bound.warning("agent_execution_failed", error_class=f.error_class)
    raise SkillFailed(f.error_class, f.message, retryable=f.retryable, execution_id=execution_id)


def parse_task(task: Task, skill: str) -> tuple[SkillResult | None, SkillFailure | None]:
    for art in task.artifacts or []:
        data = art.data()
        if data and SKILL_RESULT_KEY in data:
            try:
                return SkillResult.model_validate(data[SKILL_RESULT_KEY]), None
            except ValidationError:
                return None, SkillFailure(
                    skill=skill, error_class="InvalidAgentResult", message="unparseable result"
                )
    msg = task.status.message
    if msg is not None:
        data = msg.data()
        if data and SKILL_FAILURE_KEY in data:
            try:
                return None, SkillFailure.model_validate(data[SKILL_FAILURE_KEY])
            except ValidationError:
                pass
        text = msg.text()
        if text:
            return None, SkillFailure(skill=skill, error_class="AgentFailed", message=text[:2000])
    return None, None


async def _finish(
    sessionmaker: async_sessionmaker[AsyncSession],
    execution_id: uuid.UUID,
    a2a_id: uuid.UUID,
    task: Task | None,
    usage: list[LLMUsage],
    error_class: str | None,
    error_message: str | None,
) -> None:
    async with sessionmaker() as s, s.begin():
        await finish_in(s, execution_id, a2a_id, task, usage, error_class, error_message)


async def finish_in(
    s: AsyncSession,
    execution_id: uuid.UUID,
    a2a_id: uuid.UUID,
    task: Task | None,
    usage: list[LLMUsage],
    error_class: str | None,
    error_message: str | None,
) -> None:
    """Record the outcome of one A2A task in the caller's transaction (execution, A2A trail, costs)."""
    ex = await s.get(AgentExecution, execution_id, with_for_update=True)
    a2a = await s.get(A2ATask, a2a_id)
    assert ex is not None
    assert a2a is not None
    now = utcnow()
    if task is not None:
        a2a.remote_task_id = task.id
        a2a.context_id = task.context_id
        a2a.state = _STATE.get(task.status.state, A2ATaskState.FAILED)
        inbound_id = task.status.message.message_id if task.status.message else f"result:{task.id}"
        s.add(
            A2AMessage(
                a2a_task_id=a2a.id,
                message_id=f"in:{inbound_id}",
                direction=MessageDirection.INBOUND,
                role="agent",
                parts_summary={
                    "state": task.status.state.value,
                    "artifacts": len(task.artifacts or []),
                    "llm_calls": len(usage),
                },
            )
        )
    else:
        a2a.state = A2ATaskState.FAILED
    a2a.last_event_at = now
    await record_llm_calls(s, ex, usage)
    ok = error_class is None
    ex.status = ExecutionStatus.SUCCEEDED if ok else ExecutionStatus.FAILED
    ex.finished_at = now
    ex.error_class = error_class
    ex.error_message = (error_message or "")[:4000] or None
    record_event(
        s,
        event_type="a2a.task.state_changed",
        actor=SYSTEM,
        entity_type="a2a_task",
        entity_id=a2a.id,
        project_id=ex.project_id,
        data={"state": a2a.state.value},
    )
    record_event(
        s,
        event_type="agent.execution.succeeded" if ok else "agent.execution.failed",
        actor=SYSTEM,
        entity_type="agent_execution",
        entity_id=ex.id,
        project_id=ex.project_id,
        data={
            "skill": ex.skill,
            "attempt": ex.attempt,
            "llm_calls": len(usage),
            **({} if ok else {"error_class": error_class, "error": (error_message or "")[:300]}),
        },
    )
