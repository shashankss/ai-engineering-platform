"""Budget guard and cost accounting for LLM calls reported by agents.

Agents make the LLM calls and report each one (`aiep_contracts.skills.LLMUsage`) in their A2A result,
including
on failure. Every call is recorded in `llm_calls`, rolled up into its `agent_executions` row and the project's
`spent_usd` (atomic UPDATEs, so concurrent agents can't lose increments), and emitted as an event.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal

from aiep_contracts.skills import LLMUsage
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.persistence.models import AgentExecution, LLMCall, Project


class BudgetExceeded(Exception):
    """The project's LLM budget is used up. The workflow stops and asks for intervention."""


async def remaining_budget(session: AsyncSession, project_id: uuid.UUID) -> Decimal | None:
    """What is left of the budget (None = unlimited). Raises BudgetExceeded when nothing is left."""
    row = (
        await session.execute(select(Project.budget_usd, Project.spent_usd).where(Project.id == project_id))
    ).one_or_none()
    if row is None or row.budget_usd is None:
        return None
    left = Decimal(row.budget_usd) - Decimal(row.spent_usd)
    if left <= 0:
        raise BudgetExceeded(
            f"project budget exhausted: spent {row.spent_usd:.2f} of {row.budget_usd:.2f} USD"
        )
    return left


async def ensure_budget(session: AsyncSession, project_id: uuid.UUID, estimate: Decimal = Decimal(0)) -> None:
    """Refuse a call once the project's budget is used up (or would be by `estimate`)."""
    left = await remaining_budget(session, project_id)
    if left is not None and estimate > 0 and estimate > left:
        raise BudgetExceeded(f"estimated cost {estimate:.2f} USD exceeds the remaining {left:.2f} USD")


async def record_llm_calls(
    session: AsyncSession, execution: AgentExecution, usage: Sequence[LLMUsage]
) -> Decimal:
    """Add the calls to the caller's transaction. Returns their total cost. Caller commits."""
    total = Decimal(0)
    prompt = completion = 0
    for u in usage:
        session.add(
            LLMCall(
                execution_id=execution.id,
                model=u.model,
                provider=u.provider,
                generation_id=u.generation_id,
                prompt_tokens=u.prompt_tokens,
                completion_tokens=u.completion_tokens,
                cost_usd=u.cost_usd,
                latency_ms=u.latency_ms,
                status=u.status,
            )
        )
        total += u.cost_usd
        prompt += u.prompt_tokens
        completion += u.completion_tokens
        record_event(
            session,
            event_type="agent.llm_call.completed",
            actor=SYSTEM,
            entity_type="agent_execution",
            entity_id=execution.id,
            project_id=execution.project_id,
            data={
                "model": u.model,
                "prompt_tokens": u.prompt_tokens,
                "completion_tokens": u.completion_tokens,
                "cost_usd": str(u.cost_usd),
                "latency_ms": u.latency_ms,
            },
        )
    if not usage:
        return total
    await session.execute(
        update(AgentExecution)
        .where(AgentExecution.id == execution.id)
        .values(
            prompt_tokens=AgentExecution.prompt_tokens + prompt,
            completion_tokens=AgentExecution.completion_tokens + completion,
            cost_usd=AgentExecution.cost_usd + total,
            model=usage[-1].model,
        )
        .execution_options(synchronize_session=False)
    )
    if total > 0:
        new_spent = await session.scalar(
            update(Project)
            .where(Project.id == execution.project_id)
            .values(spent_usd=Project.spent_usd + total)
            .returning(Project.spent_usd)
        )
        budget = await session.scalar(select(Project.budget_usd).where(Project.id == execution.project_id))
        if budget is not None and new_spent is not None and new_spent >= budget:
            record_event(
                session,
                event_type="budget.exceeded",
                actor=SYSTEM,
                entity_type="project",
                entity_id=execution.project_id,
                project_id=execution.project_id,
                data={"spent_usd": str(new_spent), "budget_usd": str(budget)},
            )
    return total
