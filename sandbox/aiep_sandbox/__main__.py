"""Run the sandbox runner: `python -m aiep_sandbox` (the egress proxy: `python -m aiep_sandbox.proxy`)."""

from __future__ import annotations

import uvicorn

from aiep_sandbox.app import create_app
from aiep_sandbox.config import SandboxSettings
from aiep_sandbox.logs import configure_logging


def main() -> None:
    s = SandboxSettings()
    token = s.sandbox_runner_token.get_secret_value()
    if len(token) < 24:
        raise SystemExit("SANDBOX_RUNNER_TOKEN must be set (24+ characters)")
    configure_logging(s.log_level, [token])
    uvicorn.run(create_app(s), host=s.host, port=s.port, log_config=None)


if __name__ == "__main__":
    main()
