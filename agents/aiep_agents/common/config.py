"""Agent service settings (env only; never hardcode secrets)."""

from __future__ import annotations

import os
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def secrets_dir() -> str | None:
    """Docker secrets (one file per setting, named like the field: /run/secrets/jwt_secret). Environment
    variables still win, so production keeps secret values out of .env and mounts them as secrets."""
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if os.path.isdir(path) else None


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # an empty variable falls back to the secret file (prod overlay blanks them)
        secrets_dir=secrets_dir(),
    )

    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    host: str = "0.0.0.0"  # noqa: S104 (container service)
    port: int = 8080
    # The URL other services use to reach this agent; published in the Agent Card.
    agent_public_url: str = "http://localhost:8080"
    # Bearer token the orchestrator presents on A2A calls (shared with the worker).
    agent_a2a_token: SecretStr = SecretStr("")
    max_concurrency: int = 4
    otel_exporter_otlp_endpoint: str = ""  # tracing off when empty

    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_allow_paid: bool = False
    llm_timeout_seconds: float = 180.0
    supervisor_model: str = "z-ai/glm-5.3:free"
    supervisor_fallback_models: str = "google/gemma-4-31b-it:free,openrouter/free"
    engineering_model: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    engineering_fallback_models: str = "z-ai/glm-5.3:free,openrouter/free"

    @staticmethod
    def _split(raw: str) -> list[str]:
        return [m.strip() for m in raw.split(",") if m.strip()]

    @property
    def supervisor_fallbacks(self) -> list[str]:
        return self._split(self.supervisor_fallback_models)

    @property
    def engineering_fallbacks(self) -> list[str]:
        return self._split(self.engineering_fallback_models)

    def secret_values(self) -> list[str]:
        vals = [self.agent_a2a_token.get_secret_value(), self.openrouter_api_key.get_secret_value()]
        return [v for v in vals if v and len(v) >= 6]

    def validate_for_runtime(self) -> None:
        token = self.agent_a2a_token.get_secret_value()
        if len(token) < 24 and self.environment in ("staging", "production"):
            raise ValueError("AGENT_A2A_TOKEN must be a strong random value outside development")
