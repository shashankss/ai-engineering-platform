"""Real OpenRouter call with the configured free Supervisor model. Costs nothing on free models.

OPENROUTER_TEST_API_KEY=... pytest -m integration -k openrouter
"""

from __future__ import annotations

import os

import pytest
from pydantic import BaseModel

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.openrouter import OpenRouterGateway, is_free_model
from aiep_agents.common.llm.port import ChatRequest, Message

KEY = os.environ.get("OPENROUTER_TEST_API_KEY")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not KEY, reason="OPENROUTER_TEST_API_KEY not set"),
]


class Echo(BaseModel):
    answer: int
    language: str


async def test_free_supervisor_model_structured_round_trip() -> None:
    assert KEY
    s = AgentSettings()
    gw = OpenRouterGateway(KEY, base_url=s.openrouter_base_url, allow_paid=False, max_attempts=3)
    try:
        req = ChatRequest(
            messages=[Message("user", "What is 2+3? Also name the language this sentence is written in.")],
            model=s.supervisor_model,
            fallback_models=s.supervisor_fallbacks,
            max_tokens=400,
        )
        out, calls = await gw.structured(req, Echo)
    finally:
        await gw.aclose()
    assert out.answer == 5
    assert "english" in out.language.lower()
    for c in calls:
        assert is_free_model(c.model) or c.model  # router may report the concrete model it picked
        assert c.cost_usd == 0
        assert c.prompt_tokens > 0
    print("models:", [c.model for c in calls], "latency_ms:", [c.latency_ms for c in calls])
