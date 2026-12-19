"""Application settings loaded from environment variables (never hardcode secrets)."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_PLACEHOLDERS = {"change-me", "", "changeme"}


def secrets_dir() -> str | None:
    """Docker secrets (one file per setting, named like the field: /run/secrets/jwt_secret). Environment
    variables still win, so production keeps secret values out of .env and mounts them as secrets."""
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if os.path.isdir(path) else None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # an empty variable falls back to the secret file (prod overlay blanks them)
        secrets_dir=secrets_dir(),
    )

    environment: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"
    public_base_url: str = "http://localhost"

    database_url: str = "postgresql+asyncpg://platform:platform@localhost:5432/platform"
    redis_url: str = "redis://localhost:6379/0"
    events_stream: str = "events"
    events_stream_maxlen: int = 100_000

    jwt_secret: SecretStr = SecretStr("change-me")
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "aiep"
    access_token_ttl_minutes: int = 60
    login_max_failures: int = 10  # per email and per client IP within the window (0 = off)
    login_lockout_seconds: int = 900
    hsts_enabled: bool = False  # send Strict-Transport-Security (only behind TLS)

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: SecretStr | None = None

    # Single sign-on (OpenID Connect). Enabled when issuer and client id are set; local logins keep working.
    oidc_issuer: str = ""  # e.g. https://login.microsoftonline.com/<tenant>/v2.0, https://accounts.google.com
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_redirect_uri: str = ""  # default: {PUBLIC_BASE_URL}/api/v1/auth/oidc/callback
    oidc_scopes: str = "openid email profile"
    oidc_role_claim: str = ""  # e.g. "groups" or "roles"; empty = roles are managed in the platform
    oidc_role_map: dict[str, str] = Field(default_factory=dict)  # {"aiep-admins": "admin", ...}
    oidc_default_role: str = "viewer"
    oidc_auto_provision: bool = True
    oidc_provider_name: str = "SSO"  # label on the sign-in button

    # Service (agent/worker) tokens: comma separated "name:token" pairs.
    service_tokens: SecretStr = SecretStr("")

    # Jira Cloud (system of record for tasks). One Jira project for the platform; each platform project is a
    # label. Sync is disabled unless URL, email, API token and project key are all set.
    jira_url: str = ""  # https://<site>.atlassian.net
    jira_email: str = ""  # the bot account the API token belongs to
    jira_api_token: SecretStr = SecretStr("")
    jira_project_key: str = ""
    jira_webhook_secret: SecretStr = SecretStr("")
    jira_link_type: str = "Blocks"
    jira_status_map: dict[str, str] = Field(default_factory=dict)
    jira_type_map: dict[str, str] = Field(default_factory=dict)
    jira_priority_map: dict[str, str] = Field(default_factory=dict)

    # LLM models (OpenRouter) are used by the agent services, not by the platform. The platform keeps the
    # names only to show them in the Agent Control Center; the OpenRouter key is listed so it is redacted.
    openrouter_api_key: SecretStr = SecretStr("")
    supervisor_model: str = "z-ai/glm-5.3:free"
    supervisor_fallback_models: str = "google/gemma-4-31b-it:free,openrouter/free"
    engineering_model: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    engineering_fallback_models: str = "z-ai/glm-5.3:free,openrouter/free"

    # Agents (A2A). Cards are discovered from these base URLs; AGENT_A2A_TOKEN authenticates our calls.
    agent_registry_urls: str = ""
    agent_a2a_token: SecretStr = SecretStr("")
    agent_call_timeout_seconds: float = 900.0

    # Lifecycle workflow (LangGraph).
    workflow_autostart: bool = True  # new projects start the workflow
    srs_approval_required: bool = True  # human SRS approval gate (stage 2 -> 3)
    srs_max_revisions: int = 3  # change requests before the workflow escalates
    workflow_stale_after_seconds: int = 1800  # a "running" run with no live lock after this is re-queued

    # Async A2A delegation (Phase 4): agents POST results to {PLATFORM_INTERNAL_URL}/api/v1/internal/a2a/...
    platform_internal_url: str = "http://api:8000"
    a2a_reconcile_after_seconds: int = 30
    circuit_breaker_threshold: int = 5
    # Delegated tasks one agent works on at once (0 = no limit); further steps wait in line (fair, FIFO).
    agent_max_inflight: int = 4
    circuit_breaker_cooldown_seconds: int = 60
    arch_approval_required: bool = True  # human architecture approval gate (stage 7)
    arch_max_auto_revisions: int = 2  # Supervisor "revise" verdicts before going to the human anyway
    arch_max_revisions: int = 3  # human change requests before the workflow escalates

    # GitHub (Phase 5): fine-grained PAT scoped to the project test repo. The platform only reads (repo, PRs,
    # checks); pushes and PRs go through the MCP gateway, which holds its own copy of the token.
    github_token: SecretStr = SecretStr("")
    github_api_url: str = "https://api.github.com"
    github_webhook_secret: SecretStr = SecretStr("")
    github_default_repo: str = ""  # owner/name linked automatically when a project reaches development

    # Tools and sandboxes (Phase 5). The worker mints per-execution tool tokens for the MCP gateway.
    mcp_token_secret: SecretStr = SecretStr("")
    mcp_admin_token: SecretStr = SecretStr("")
    mcp_admin_url: str = "http://mcp-gateway:8080"
    mcp_public_url: str = "http://mcp-gateway:8080/mcp"  # what the Engineering Agent connects to
    tool_token_ttl_seconds: int = 7200
    tool_audit_token: SecretStr = SecretStr("")  # the gateway records tool calls with it

    # Development stage (stages 8-11).
    development_stage_enabled: bool = True
    dev_max_tasks_per_run: int = 0  # 0 = every ready task (Phase 6 runs on to release)
    dev_max_agent_steps: int = 30
    dev_max_step_attempts: int = 3
    ci_poll_seconds: int = 30
    ci_timeout_minutes: int = 60

    # QA, review and release (stages 12-17, Phase 6). Off = the Phase 5 ending (CI result -> task status).
    qa_stage_enabled: bool = True
    rework_max_attempts: int = 3  # code.fix rounds after CI/test failures before a human intervention
    review_max_auto_rounds: int = 2  # Supervisor "request_changes" rounds before the human review anyway
    code_review_approval_required: bool = True  # human code review before merge
    merge_on_approval: bool = True  # the platform squash-merges after the human approval (agents never merge)
    release_approval_required: bool = True
    deployment_approval_required: bool = True

    # Governance
    approval_ttl_hours: float = 0  # pending approvals expire after this (0 = never)
    notify_webhook_url: str = ""  # Slack-compatible incoming webhook for approvals and failures
    metrics_enabled: bool = True  # Prometheus /metrics (internal network only)
    otel_exporter_otlp_endpoint: str = ""  # e.g. http://tempo:4318; empty = tracing off

    # Artifact store: a local volume until the S3-compatible store is chosen (decisions.md).
    artifacts_dir: str = "./.artifacts"

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    default_project_budget_usd: float = 25.0

    @field_validator("log_level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    def validate_for_runtime(self) -> None:
        """Refuse to start outside dev/test with placeholder secrets."""
        secret = self.jwt_secret.get_secret_value()
        weak = secret in _INSECURE_PLACEHOLDERS or secret.startswith("change-me") or len(secret) < 32
        if self.environment in ("staging", "production") and weak:
            raise ValueError("JWT_SECRET must be set to a strong value (>=32 chars) outside development")

    def parsed_service_tokens(self) -> dict[str, str]:
        """Return {token: service_name}."""
        out: dict[str, str] = {}
        raw = self.service_tokens.get_secret_value()
        for pair in filter(None, (p.strip() for p in raw.split(","))):
            name, _, token = pair.partition(":")
            if name and token:
                out[token] = name
        return out

    @staticmethod
    def _split(raw: str) -> list[str]:
        return [m.strip() for m in raw.split(",") if m.strip()]

    @property
    def supervisor_fallbacks(self) -> list[str]:
        return self._split(self.supervisor_fallback_models)

    @property
    def engineering_fallbacks(self) -> list[str]:
        return self._split(self.engineering_fallback_models)

    @property
    def agent_registry(self) -> list[str]:
        return self._split(self.agent_registry_urls)

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id)

    @property
    def oidc_redirect(self) -> str:
        return self.oidc_redirect_uri or self.public_base_url.rstrip("/") + "/api/v1/auth/oidc/callback"

    @property
    def github_enabled(self) -> bool:
        return bool(self.github_token.get_secret_value())

    @property
    def tools_enabled(self) -> bool:
        return len(self.mcp_token_secret.get_secret_value()) >= 32 and bool(
            self.mcp_admin_token.get_secret_value()
        )

    @property
    def jira_enabled(self) -> bool:
        return bool(
            self.jira_url
            and self.jira_email
            and self.jira_project_key
            and self.jira_api_token.get_secret_value()
        )

    def secret_values(self) -> list[str]:
        """Concrete secret values to scrub from logs."""
        vals = [
            self.jwt_secret.get_secret_value(),
            *self.parsed_service_tokens().keys(),
            self.jira_api_token.get_secret_value(),
            self.jira_webhook_secret.get_secret_value(),
            self.openrouter_api_key.get_secret_value(),
            self.agent_a2a_token.get_secret_value(),
            self.github_token.get_secret_value(),
            self.github_webhook_secret.get_secret_value(),
            self.mcp_token_secret.get_secret_value(),
            self.mcp_admin_token.get_secret_value(),
            self.tool_audit_token.get_secret_value(),
            self.oidc_client_secret.get_secret_value(),
        ]
        if self.bootstrap_admin_password:
            vals.append(self.bootstrap_admin_password.get_secret_value())
        return [v for v in vals if v and v not in _INSECURE_PLACEHOLDERS and len(v) >= 6]


@lru_cache
def get_settings() -> Settings:
    return Settings()
