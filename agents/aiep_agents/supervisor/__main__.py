"""Run the Supervisor agent as an A2A service: `python -m aiep_agents.supervisor`."""

from __future__ import annotations

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.port import LLMGateway
from aiep_agents.common.service import serve
from aiep_agents.supervisor.agent import SupervisorAgent


def make_agent(gateway: LLMGateway, settings: AgentSettings) -> SupervisorAgent:
    return SupervisorAgent(
        gateway, model=settings.supervisor_model, fallback_models=settings.supervisor_fallbacks
    )


if __name__ == "__main__":
    serve("supervisor-agent", make_agent)
