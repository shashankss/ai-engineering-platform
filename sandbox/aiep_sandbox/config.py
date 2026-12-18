"""Sandbox runner and egress proxy settings (env only)."""

from __future__ import annotations

import os

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def secrets_dir() -> str | None:
    """Docker secrets (one file per setting, named like the field: /run/secrets/jwt_secret). Environment
    variables still win, so production keeps secret values out of .env and mounts them as secrets."""
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if os.path.isdir(path) else None


class SandboxSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # an empty variable falls back to the secret file (prod overlay blanks them)
        secrets_dir=secrets_dir(),
    )

    log_level: str = "INFO"
    host: str = "0.0.0.0"  # noqa: S104 (container service)
    port: int = 8080
    # Bearer token the MCP gateway presents. The runner is reachable only on the internal tools network.
    sandbox_runner_token: SecretStr = SecretStr("")
    docker_socket: str = "/var/run/docker.sock"

    # The sandbox container. A stock image: AI-generated code needs only Python; git runs in the gateway.
    sandbox_image: str = "python:3.12-slim"
    sandbox_user: str = "10001:10001"
    # Container runtime for sandboxes: "" = the engine default (runc); "runsc" = gVisor (a user-space kernel:
    # a much smaller host attack surface). The runtime must be installed and registered on the Docker host.
    sandbox_runtime: str = ""
    sandbox_volume: str = "aiep_workspaces"  # mounted with a per-workspace sub-path, never the whole volume
    sandbox_network: str = "aiep_sandbox"  # internal network: the egress proxy is the only way out
    sandbox_proxy_url: str = "http://egress-proxy:3128"
    sandbox_memory_mb: int = 1024
    sandbox_cpus: float = 1.0
    sandbox_pids_limit: int = 256
    sandbox_tmp_mb: int = 512
    sandbox_ttl_seconds: int = 7200
    reap_interval_seconds: int = 60
    command_timeout_max_seconds: int = 900
    output_limit_bytes: int = 64 * 1024

    # Egress proxy
    proxy_port: int = 3128
    egress_allow: str = (
        "pypi.org,files.pythonhosted.org,registry.npmjs.org,github.com,codeload.github.com,"
        "objects.githubusercontent.com"
    )
    egress_ports: str = "443"

    def allow_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.egress_allow.split(",") if h.strip()]

    def allow_ports(self) -> set[int]:
        return {int(p) for p in self.egress_ports.split(",") if p.strip()}
