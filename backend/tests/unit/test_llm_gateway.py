"""OpenRouter gateway against a mocked HTTP transport, plus budget/cost accounting on SQLite."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import func, select

from app.domain.enums import AgentRole
from app.integrations.llm.openrouter import OpenRouterGateway, is_free_model
from app.integrations.llm.port import (
    BudgetExceeded,
    ChatRequest,
    ChatResult,
    LLMError,
    Message,
    PaidModelRefused,
    StructuredOutputError,
)
from app.persistence.db import Database
from app.persistence.models import AgentDefinition, AgentExecution, AuditEvent, LLMCall, Project, User
from app.services.llm_usage import ensure_budget, record_llm_calls

FREE = "z-ai/glm-5.3:free"


def completion(
    content: str, *, model: str = FREE, cost: float = 0.0, tokens: tuple[int, int] = (10, 5)
) -> dict[str, Any]:
    return {
        "id": "gen-1",
        "model": model,
        "provider": "Z.AI",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1], "cost": cost},
    }


class Recorder:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def body(self, i: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[i].content)


def gateway(responses: list[httpx.Response | Exception], **kw: Any) -> tuple[OpenRouterGateway, Recorder]:
    rec = Recorder(responses)
    gw = OpenRouterGateway("sk-test-key", transport=httpx.MockTransport(rec), backoff_base=0.0, **kw)
    return gw, rec


def req(model: str = FREE, fallbacks: list[str] | None = None) -> ChatRequest:
    return ChatRequest(messages=[Message("user", "hi")], model=model, fallback_models=fallbacks or [])


def ok(content: str = "hello", **kw: Any) -> httpx.Response:
    return httpx.Response(200, json=completion(content, **kw))


class TestChat:
    async def test_payload_and_result(self) -> None:
        gw, rec = gateway([ok("hello", model="google/gemma-4-31b-it:free", cost=0.0)])
        r = await gw.chat(req(fallbacks=["google/gemma-4-31b-it:free", FREE]))
        body = rec.body()
        assert rec.requests[0].url.path.endswith("/chat/completions")
        assert rec.requests[0].headers["Authorization"] == "Bearer sk-test-key"
        assert body["model"] == FREE
        assert body["models"] == [FREE, "google/gemma-4-31b-it:free"]  # deduped, order kept
        assert body["usage"] == {"include": True}
        assert "response_format" not in body
        assert r.content == "hello"
        assert r.model == "google/gemma-4-31b-it:free"  # the fallback that answered
        assert (r.prompt_tokens, r.completion_tokens, r.cost_usd) == (10, 5, Decimal("0.0"))
        assert r.provider == "Z.AI"
        assert r.generation_id == "gen-1"

    async def test_paid_models_refused_without_any_http_call(self) -> None:
        gw, rec = gateway([])
        with pytest.raises(PaidModelRefused, match="anthropic/claude"):
            await gw.chat(req(fallbacks=["anthropic/claude-x"]))
        assert rec.requests == []

    async def test_paid_models_allowed_when_enabled(self) -> None:
        gw, _ = gateway([ok(model="openai/gpt-x", cost=0.0123)], allow_paid=True)
        r = await gw.chat(req(model="openai/gpt-x"))
        assert r.cost_usd == Decimal("0.0123")

    def test_free_model_detection(self) -> None:
        assert is_free_model("z-ai/glm-5.3:free")
        assert is_free_model("openrouter/free")
        assert not is_free_model("openai/gpt-x")
        assert not is_free_model("~z-ai/glm-latest")

    async def test_retries_rate_limit_then_succeeds(self) -> None:
        gw, rec = gateway(
            [
                httpx.Response(
                    429,
                    json={"error": {"code": 429, "message": "rate limited"}},
                    headers={"Retry-After": "0"},
                ),
                httpx.ConnectError("boom"),
                ok("later"),
            ]
        )
        r = await gw.chat(req())
        assert r.content == "later"
        assert r.attempts == 3
        assert len(rec.requests) == 3

    async def test_gives_up_after_max_attempts(self) -> None:
        gw, rec = gateway([httpx.Response(503, json={"error": {"code": 503, "message": "down"}})] * 4)
        with pytest.raises(LLMError) as ei:
            await gw.chat(req())
        assert ei.value.retryable
        assert len(rec.requests) == 4

    @pytest.mark.parametrize(
        ("status", "message", "expect"),
        [
            (401, "No auth credentials found", "API key"),
            (402, "Insufficient credits", "insufficient credits"),
            (404, "No endpoints found matching your data policy", "privacy"),
            (400, "bad request", "bad request"),
        ],
    )
    async def test_non_retryable_errors_explained(self, status: int, message: str, expect: str) -> None:
        gw, rec = gateway([httpx.Response(status, json={"error": {"code": status, "message": message}})])
        with pytest.raises(LLMError, match=expect) as ei:
            await gw.chat(req())
        assert not ei.value.retryable
        assert ei.value.status == status
        assert len(rec.requests) == 1

    async def test_error_inside_200_body_is_an_error(self) -> None:
        gw, rec = gateway(
            [
                httpx.Response(200, json={"error": {"code": 502, "message": "upstream died"}}),
                ok("fine"),
            ]
        )
        assert (await gw.chat(req())).content == "fine"
        assert len(rec.requests) == 2

    async def test_empty_completion_retried(self) -> None:
        gw, _ = gateway([ok(""), ok("second")])
        assert (await gw.chat(req())).content == "second"

    async def test_api_key_never_logged(self, capsys: pytest.CaptureFixture[str]) -> None:
        gw, _ = gateway([httpx.Response(400, json={"error": {"code": 400, "message": "nope"}})])
        with pytest.raises(LLMError):
            await gw.chat(req())
        assert "sk-test-key" not in capsys.readouterr().out

    def test_missing_key_rejected(self) -> None:
        with pytest.raises(LLMError, match="OPENROUTER_API_KEY"):
            OpenRouterGateway("")


class Plan(BaseModel):
    title: str
    steps: list[str]


class TestStructured:
    async def test_valid_json_in_code_fence(self) -> None:
        gw, rec = gateway([ok('```json\n{"title": "T", "steps": ["a", "b"]}\n```')])
        plan, calls = await gw.structured(req(), Plan)
        assert plan == Plan(title="T", steps=["a", "b"])
        assert len(calls) == 1
        body = rec.body()
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["name"] == "Plan"
        assert "JSON Schema" in body["messages"][-1]["content"]

    async def test_leading_prose_tolerated(self) -> None:
        gw, _ = gateway([ok('Sure! Here it is: {"title": "T", "steps": []} hope that helps')])
        plan, _ = await gw.structured(req(), Plan)
        assert plan.title == "T"

    async def test_invalid_then_repaired(self) -> None:
        gw, rec = gateway([ok('{"title": "T"}'), ok('{"title": "T", "steps": ["x"]}')])
        plan, calls = await gw.structured(req(), Plan)
        assert plan.steps == ["x"]
        assert len(calls) == 2  # both calls are returned for cost accounting
        repair = rec.body(1)["messages"]
        assert repair[-2] == {"role": "assistant", "content": '{"title": "T"}'}
        assert "steps" in repair[-1]["content"]
        assert rec.body(1)["temperature"] == 0.0

    async def test_invalid_twice_raises(self) -> None:
        gw, _ = gateway([ok("not json"), ok("still not json")])
        with pytest.raises(StructuredOutputError, match="Plan"):
            await gw.structured(req(), Plan)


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


def result(cost: str, model: str = FREE) -> ChatResult:
    return ChatResult("x", model, "P", "g", 100, 20, Decimal(cost), 50)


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
