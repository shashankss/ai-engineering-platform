"""OpenRouter gateway against a mocked HTTP transport."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from aiep_agents.common.llm.openrouter import OpenRouterGateway, is_free_model
from aiep_agents.common.llm.port import (
    ChatRequest,
    LLMError,
    Message,
    PaidModelRefused,
    StructuredOutputError,
)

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
        body: dict[str, Any] = json.loads(self.requests[i].content)
        return body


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

    async def test_truncated_answer_is_retried_with_a_bigger_budget(self) -> None:
        cut = completion('{"title": "T", "steps": ["a very long', tokens=(10, 8000))
        cut["choices"][0]["finish_reason"] = "length"
        gw, rec = gateway([httpx.Response(200, json=cut), ok('{"title": "T", "steps": ["a"]}')])
        request = ChatRequest(messages=[Message("user", "hi")], model=FREE, max_tokens=8_000)
        plan, calls = await gw.structured(request, Plan)
        assert plan.steps == ["a"]
        assert len(calls) == 2
        retry = rec.body(1)
        assert retry["max_tokens"] == 16_000
        assert "cut off" in retry["messages"][-1]["content"]
        assert all(m["role"] != "assistant" for m in retry["messages"])  # the cut-off text is not fed back

    async def test_empty_answer_at_the_limit_gets_a_bigger_budget(self) -> None:
        empty = completion("", tokens=(10, 4000))
        empty["choices"][0]["finish_reason"] = "length"
        gw, rec = gateway([httpx.Response(200, json=empty), ok('{"title": "T", "steps": []}')])
        request = ChatRequest(messages=[Message("user", "hi")], model=FREE, max_tokens=4_000)
        plan, calls = await gw.structured(request, Plan)
        assert plan.title == "T"
        assert len(rec.requests) == 2  # not retried with the same budget first
        assert rec.body(1)["max_tokens"] == 8_000
        assert [c.completion_tokens for c in calls] == [4000, 5]  # the empty call is still costed

    async def test_plain_chat_reports_the_output_limit(self) -> None:
        from aiep_agents.common.llm.port import OutputLimitReached

        empty = completion("")
        empty["choices"][0]["finish_reason"] = "length"
        gw, rec = gateway([httpx.Response(200, json=empty)])
        with pytest.raises(OutputLimitReached) as err:
            await gw.chat(req())
        assert len(rec.requests) == 1
        assert err.value.calls[0].finish_reason == "length"

    async def test_truncation_budget_has_a_ceiling(self) -> None:
        cut = completion('{"title": "T", "steps": ["x', tokens=(10, 30000))
        cut["choices"][0]["finish_reason"] = "length"
        gw, rec = gateway([httpx.Response(200, json=cut), ok('{"title": "T", "steps": []}')])
        await gw.structured(
            ChatRequest(messages=[Message("user", "hi")], model=FREE, max_tokens=30_000), Plan
        )
        assert rec.body(1)["max_tokens"] == 32_000

    async def test_invalid_twice_raises(self) -> None:
        gw, _ = gateway([ok("not json"), ok("still not json")])
        with pytest.raises(StructuredOutputError, match="Plan"):
            await gw.structured(req(), Plan)
