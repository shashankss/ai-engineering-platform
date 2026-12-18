"""Run the Engineering agent as an A2A service: `python -m aiep_agents.engineering`."""

from __future__ import annotations

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.port import LLMGateway
from aiep_agents.common.service import serve
from aiep_agents.engineering.agent import EngineeringAgent


def make_agent(gateway: LLMGateway, settings: AgentSettings) -> EngineeringAgent:
    return EngineeringAgent(
        gateway, model=settings.engineering_model, fallback_models=settings.engineering_fallbacks
    )


if __name__ == "__main__":
    serve("engineering-agent", make_agent)
