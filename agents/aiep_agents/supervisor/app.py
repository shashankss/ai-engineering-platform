"""Supervisor service wiring: settings → OpenRouter gateway → SupervisorAgent → A2A app."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.openrouter import OpenRouterGateway
from aiep_agents.common.llm.port import ChatRequest, ChatResult, LLMError, LLMGateway, T
from aiep_agents.common.logging import configure_logging
from aiep_agents.common.server import create_a2a_app
from aiep_agents.supervisor.agent import SupervisorAgent


class _MissingKeyGateway:
    """Lets the service start (card discovery, health) without a key; every skill fails with a clear error."""

    async def chat(self, request: ChatRequest) -> ChatResult:
        raise LLMError("OPENROUTER_API_KEY is not set on the supervisor-agent service")

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        raise LLMError("OPENROUTER_API_KEY is not set on the supervisor-agent service")


def create_app(settings: AgentSettings) -> FastAPI:
    settings.validate_for_runtime()
    configure_logging(settings.log_level, settings.secret_values())
    key = settings.openrouter_api_key.get_secret_value()
    gateway: LLMGateway
    closer: OpenRouterGateway | None = None
    if key:
        closer = OpenRouterGateway(
            key,
            base_url=settings.openrouter_base_url,
            allow_paid=settings.llm_allow_paid,
            timeout=settings.llm_timeout_seconds,
        )
        gateway = closer
    else:
        gateway = _MissingKeyGateway()
    agent = SupervisorAgent(
        gateway, model=settings.supervisor_model, fallback_models=settings.supervisor_fallbacks
    )
    app = create_a2a_app(
        agent,
        public_url=settings.agent_public_url,
        token=settings.agent_a2a_token.get_secret_value(),
        max_concurrency=settings.max_concurrency,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if closer is not None:
            await closer.aclose()

    app.router.lifespan_context = lifespan
    return app
