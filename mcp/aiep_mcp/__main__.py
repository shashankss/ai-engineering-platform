"""Run the MCP gateway: `python -m aiep_mcp`."""

from __future__ import annotations

import uvicorn

from aiep_mcp.clients import GitHubClient, PlatformAudit, SandboxRunnerClient
from aiep_mcp.config import GatewaySettings
from aiep_mcp.git import Git
from aiep_mcp.logs import configure_logging
from aiep_mcp.server import build_app, build_server
from aiep_mcp.tools import ToolService
from aiep_mcp.tracing import configure_tracing, instrument_app


def main() -> None:
    s = GatewaySettings()
    for name, value in (
        ("MCP_TOKEN_SECRET", s.mcp_token_secret),
        ("MCP_ADMIN_TOKEN", s.mcp_admin_token),
        ("SANDBOX_RUNNER_TOKEN", s.sandbox_runner_token),
        ("TOOL_AUDIT_TOKEN", s.tool_audit_token),
    ):
        if len(value.get_secret_value()) < 24:
            raise SystemExit(f"{name} must be set (24+ characters)")
    configure_logging(s.log_level, s.secret_values())
    token = s.github_token.get_secret_value()
    service = ToolService(
        s,
        Git(
            token=token,
            base_url=s.github_git_url,
            author_name=s.git_author_name,
            author_email=s.git_author_email,
            allow_file_protocol=s.git_allow_file_protocol,
        ),
        GitHubClient(token, s.github_api_url),
        SandboxRunnerClient(s.sandbox_runner_url, s.sandbox_runner_token.get_secret_value()),
        PlatformAudit(s.platform_internal_url, s.tool_audit_token.get_secret_value()),
    )
    server = build_server(
        service, s.mcp_token_secret.get_secret_value(), s.mcp_admin_token.get_secret_value()
    )
    app = build_app(server, allowed_hosts=["mcp-gateway:*", "mcp-gateway", "localhost:*", "127.0.0.1:*"])
    served = (
        instrument_app(app) if configure_tracing("aiep-mcp-gateway", s.otel_exporter_otlp_endpoint) else app
    )
    uvicorn.run(served, host=s.host, port=s.port, log_config=None)


if __name__ == "__main__":
    main()
