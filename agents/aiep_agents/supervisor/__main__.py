"""Run the Supervisor agent as an A2A service: `python -m aiep_agents.supervisor`."""

from __future__ import annotations

import uvicorn

from aiep_agents.supervisor.app import create_app


def main() -> None:
    from aiep_agents.common.config import AgentSettings

    settings = AgentSettings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()
