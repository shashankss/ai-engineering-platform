"""Agent service wiring shared by every agent: settings → OpenRouter gateway → agent → A2A app."""

from __future__ import annotations

from collections.abc import Callable

import uvicorn
from fastapi import FastAPI

from aiep_agents.common.base import BaseAgent
from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.openrouter import OpenRouterGateway
from aiep_agents.common.llm.port import ChatRequest, ChatResult, LLMError, LLMGateway, T
from aiep_agents.common.logging import configure_logging
from aiep_agents.common.server import create_a2a_app
from aiep_agents.common.tracing import configure_tracing, instrument_app

AgentFactory = Callable[[LLMGateway, AgentSettings], BaseAgent]


class MissingKeyGateway:
    """Lets the service start (card discovery, health) without a key; every skill fails with a clear error."""

    def __init__(self, service: str) -> None:
        self.message = f"OPENROUTER_API_KEY is not set on the {service} service"

    async def chat(self, request: ChatRequest) -> ChatResult:
        raise LLMError(self.message)

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        raise LLMError(self.message)


def create_service(settings: AgentSettings, name: str, make_agent: AgentFactory) -> FastAPI:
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
        gateway = MissingKeyGateway(name)
    app = create_a2a_app(
        make_agent(gateway, settings),
        public_url=settings.agent_public_url,
        token=settings.agent_a2a_token.get_secret_value(),
        max_concurrency=settings.max_concurrency,
        cleanup=closer.aclose if closer is not None else None,
    )
    if configure_tracing(f"aiep-{name}", settings.otel_exporter_otlp_endpoint):
        instrument_app(app)
    return app


def serve(name: str, make_agent: AgentFactory) -> None:
    settings = AgentSettings()
    uvicorn.run(
        create_service(settings, name, make_agent), host=settings.host, port=settings.port, log_config=None
    )
