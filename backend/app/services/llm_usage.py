"""Budget guard and cost accounting for LLM calls.

Every call is recorded in `llm_calls`, rolled up into its `agent_executions` row and the project's
`spent_usd` (atomic UPDATEs, so concurrent agents can't lose increments), and emitted as an event.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.principal import SYSTEM
from app.events.outbox import record_event
from app.integrations.llm.port import BudgetExceeded, ChatResult
from app.persistence.models import AgentExecution, LLMCall, Project


async def ensure_budget(session: AsyncSession, project_id: uuid.UUID, estimate: Decimal = Decimal(0)) -> None:
    """Refuse a call once the project's budget is used up (or would be by `estimate`)."""
    row = (
        await session.execute(select(Project.budget_usd, Project.spent_usd).where(Project.id == project_id))
    ).one_or_none()
    if row is None or row.budget_usd is None:
        return
    if row.spent_usd >= row.budget_usd or (estimate > 0 and row.spent_usd + estimate > row.budget_usd):
        raise BudgetExceeded(
            f"project budget exhausted: spent {row.spent_usd:.2f} of {row.budget_usd:.2f} USD"
        )


async def record_llm_calls(
    session: AsyncSession, execution: AgentExecution, results: list[ChatResult], *, status: str = "ok"
) -> Decimal:
    """Add the calls to the caller's transaction. Returns their total cost. Caller commits."""
    total = Decimal(0)
    prompt = completion = 0
    for r in results:
        session.add(
            LLMCall(
                execution_id=execution.id,
                model=r.model,
                provider=r.provider,
                generation_id=r.generation_id,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
                cost_usd=r.cost_usd,
                latency_ms=r.latency_ms,
                status=status,
            )
        )
        total += r.cost_usd
        prompt += r.prompt_tokens
        completion += r.completion_tokens
        record_event(
            session,
            event_type="agent.llm_call.completed",
            actor=SYSTEM,
            entity_type="agent_execution",
            entity_id=execution.id,
            project_id=execution.project_id,
            data={
                "model": r.model,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "cost_usd": str(r.cost_usd),
                "latency_ms": r.latency_ms,
            },
        )
    if not results:
        return total
    await session.execute(
        update(AgentExecution)
        .where(AgentExecution.id == execution.id)
        .values(
            prompt_tokens=AgentExecution.prompt_tokens + prompt,
            completion_tokens=AgentExecution.completion_tokens + completion,
            cost_usd=AgentExecution.cost_usd + total,
            model=results[-1].model,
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
