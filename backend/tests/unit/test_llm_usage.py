"""Budget guard and cost accounting for agent-reported LLM usage (SQLite)."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from aiep_contracts.skills import LLMUsage
from sqlalchemy import func, select

from app.domain.enums import AgentRole
from app.persistence.db import Database
from app.persistence.models import AgentDefinition, AgentExecution, AuditEvent, LLMCall, Project, User
from app.services.llm_usage import BudgetExceeded, ensure_budget, record_llm_calls, remaining_budget

FREE = "z-ai/glm-5.3:free"


# --------------------------------------------------------------------------- usage + budget


async def seed_execution(db: Database, budget: Decimal | None) -> AgentExecution:
    async with db.sessionmaker() as s:
        u = User(id=uuid.uuid4(), email=f"{uuid.uuid4().hex[:8]}@x.io", display_name="o", password_hash=None)
        p = Project(slug=uuid.uuid4().hex[:10], name="P", owner_id=u.id, budget_usd=budget)
        a = AgentDefinition(
            name=f"sup-{uuid.uuid4().hex[:6]}", role=AgentRole.SUPERVISOR, card_url="http://x"
        )
        s.add_all([u, p, a])
        await s.flush()
        e = AgentExecution(project_id=p.id, agent_id=a.id, skill="requirements.analyze")
        s.add(e)
        await s.commit()
        return e


def result(cost: str, model: str = FREE) -> LLMUsage:
    return LLMUsage(
        model=model,
        provider="P",
        generation_id="g",
        prompt_tokens=100,
        completion_tokens=20,
        cost_usd=Decimal(cost),
        latency_ms=50,
    )


class TestUsage:
    async def test_free_calls_recorded_with_zero_cost(self, db: Database) -> None:
        e = await seed_execution(db, Decimal("25"))
        async with db.sessionmaker() as s:
            total = await record_llm_calls(s, e, [result("0"), result("0")])
            await s.commit()
        assert total == 0
        async with db.sessionmaker() as s:
            ex = await s.get(AgentExecution, e.id)
            assert ex is not None
            assert (ex.prompt_tokens, ex.completion_tokens, ex.cost_usd, ex.model) == (200, 40, 0, FREE)
            assert await s.scalar(select(func.count()).select_from(LLMCall)) == 2
            assert (await s.get(Project, e.project_id)).spent_usd == 0  # type: ignore[union-attr]
            n = await s.scalar(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.event_type == "agent.llm_call.completed")
            )
            assert n == 2

    async def test_paid_cost_rolls_up_and_budget_blocks(self, db: Database) -> None:
        e = await seed_execution(db, Decimal("1.00"))
        async with db.sessionmaker() as s:
            await ensure_budget(s, e.project_id)  # fresh project: allowed
            with pytest.raises(BudgetExceeded):
                await ensure_budget(s, e.project_id, estimate=Decimal("1.50"))
            await record_llm_calls(s, e, [result("0.60"), result("0.45")])
            await s.commit()
        async with db.sessionmaker() as s:
            assert (await s.get(Project, e.project_id)).spent_usd == Decimal("1.05")  # type: ignore[union-attr]
            with pytest.raises(BudgetExceeded, match=r"1\.05 of 1\.00"):
                await ensure_budget(s, e.project_id)
            n = await s.scalar(
                select(func.count()).select_from(AuditEvent).where(AuditEvent.event_type == "budget.exceeded")
            )
            assert n == 1

    async def test_no_budget_means_unlimited(self, db: Database) -> None:
        e = await seed_execution(db, None)
        async with db.sessionmaker() as s:
            await ensure_budget(s, e.project_id, estimate=Decimal("1000"))

    async def test_remaining_budget(self, db: Database) -> None:
        e = await seed_execution(db, Decimal("2.00"))
        async with db.sessionmaker() as s:
            assert await remaining_budget(s, e.project_id) == Decimal("2.00")
            await record_llm_calls(s, e, [result("0.50")])
            await s.commit()
            assert await remaining_budget(s, e.project_id) == Decimal("1.50")
