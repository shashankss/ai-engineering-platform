"""The MCP server (streamable HTTP at /mcp) and the workspace admin API used by the worker.

Tool calls authenticate with `Authorization: Bearer <per-execution tool token>`; the token's claims select the
workspace, branch and execution. Admin routes (`/admin/workspaces`) authenticate with MCP_ADMIN_TOKEN.
"""

from __future__ import annotations

import hmac
from typing import Any

import structlog
from aiep_contracts import development as dev
from aiep_contracts.tooltoken import InvalidToolToken, ToolTokenClaims, verify
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from aiep_mcp.policy import PolicyDenied
from aiep_mcp.tools import ToolFailure, ToolService

log = structlog.get_logger(__name__)


class PrepareRequest(BaseModel):
    workspace_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    base_branch: str = Field(min_length=1, max_length=200)
    branch: str = Field(min_length=1, max_length=200)


def build_server(service: ToolService, token_secret: str, admin_token: str) -> MCPServer[Any]:
    server: MCPServer[Any] = MCPServer(
        "aiep-tools",
        instructions=(
            "Tools for one task workspace: a git checkout of the project repository on the task's branch. "
            "Paths are relative to the repository root. Commands run in an isolated sandbox (no shell; "
            "give argv)."
        ),
        version="0.1.0",
    )

    def claims_of(ctx: Context[Any, Any]) -> ToolTokenClaims:
        headers = ctx.headers or {}
        auth = headers.get("authorization") or headers.get("Authorization") or ""
        try:
            return verify(token_secret, auth.removeprefix("Bearer ").strip())
        except InvalidToolToken as exc:
            raise ToolError(f"unauthorized: {exc}") from exc

    async def run(ctx: Context[Any, Any], tool: str, args: dict[str, Any]) -> dict[str, Any]:
        claims = claims_of(ctx)
        try:
            return await service.call(claims, tool, args)
        except PolicyDenied as exc:
            raise ToolError(f"denied by policy: {exc}") from exc
        except ToolFailure as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name=dev.TOOL_READ_FILE, description="Read a text file (path relative to the repository root)."
    )
    async def read_file(path: str, ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_READ_FILE, {"path": path})

    @server.tool(
        name=dev.TOOL_WRITE_FILE, description="Create or overwrite a text file with the full content."
    )
    async def write_file(path: str, content: str, ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_WRITE_FILE, {"path": path, "content": content})

    @server.tool(name=dev.TOOL_DELETE_FILE, description="Delete a file.")
    async def delete_file(path: str, ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_DELETE_FILE, {"path": path})

    @server.tool(name=dev.TOOL_LIST_DIR, description="List a directory (optionally recursively).")
    async def list_dir(ctx: Context[Any, Any], path: str = ".", recursive: bool = False) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_LIST_DIR, {"path": path, "recursive": recursive})

    @server.tool(name=dev.TOOL_SEARCH, description="Search file contents (plain text, or a regex).")
    async def search(
        pattern: str, ctx: Context[Any, Any], path: str = ".", regex: bool = False, max_results: int = 100
    ) -> dict[str, Any]:
        return await run(
            ctx,
            dev.TOOL_SEARCH,
            {"pattern": pattern, "path": path, "regex": regex, "max_results": max_results},
        )

    @server.tool(
        name=dev.TOOL_RUN_COMMAND,
        description=(
            "Run a command in the workspace sandbox, e.g. argv=['pytest','-q']. No shell: pipes, '&&' and "
            "redirects do not work. Network access is limited to package registries."
        ),
    )
    async def run_command(
        argv: list[str], ctx: Context[Any, Any], cwd: str = ".", timeout_seconds: int = 300
    ) -> dict[str, Any]:
        return await run(
            ctx, dev.TOOL_RUN_COMMAND, {"argv": argv, "cwd": cwd, "timeout_seconds": timeout_seconds}
        )

    @server.tool(name=dev.TOOL_GIT_STATUS, description="Changed files in the workspace.")
    async def git_status(ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_GIT_STATUS, {})

    @server.tool(name=dev.TOOL_GIT_DIFF, description="The diff of all changes against the last commit.")
    async def git_diff(ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_GIT_DIFF, {})

    @server.tool(
        name=dev.TOOL_GIT_COMMIT,
        description="Stage all changes and commit them. `ahead`: commits beyond the base (null: unknown).",
    )
    async def git_commit(message: str, ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_GIT_COMMIT, {"message": message})

    @server.tool(name=dev.TOOL_PUSH, description="Push the task branch (only the task branch; never forced).")
    async def push(ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_PUSH, {})

    @server.tool(name=dev.TOOL_OPEN_PR, description="Open (or find) the pull request for the task branch.")
    async def open_pull_request(title: str, ctx: Context[Any, Any], body: str = "") -> dict[str, Any]:
        return await run(ctx, dev.TOOL_OPEN_PR, {"title": title, "body": body})

    @server.tool(name=dev.TOOL_GET_CHECKS, description="CI check runs for the branch head.")
    async def get_checks(ctx: Context[Any, Any]) -> dict[str, Any]:
        return await run(ctx, dev.TOOL_GET_CHECKS, {})

    def admin(request: Request) -> bool:
        given = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        return bool(admin_token) and hmac.compare_digest(given, admin_token)

    @server.custom_route("/health", methods=["GET"], include_in_schema=False)  # type: ignore[untyped-decorator]
    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    @server.custom_route("/admin/workspaces", methods=["POST"], include_in_schema=False)  # type: ignore[untyped-decorator]
    async def prepare(request: Request) -> Response:
        if not admin(request):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        try:
            body = PrepareRequest.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"detail": f"invalid request: {exc}"[:500]}, status_code=422)
        try:
            out = await service.prepare(body.workspace_id, body.repo, body.base_branch, body.branch)
        except (PolicyDenied, ToolFailure) as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        except Exception as exc:
            log.warning("workspace_prepare_failed", workspace_id=body.workspace_id, error=str(exc)[:300])
            return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"[:500]}, status_code=502)
        return JSONResponse(out)

    @server.custom_route("/admin/workspaces/{workspace_id}", methods=["DELETE"], include_in_schema=False)  # type: ignore[untyped-decorator]
    async def destroy(request: Request) -> Response:
        if not admin(request):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        try:
            await service.destroy(str(request.path_params["workspace_id"]))
        except PolicyDenied as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        return JSONResponse({"destroyed": True})

    return server


def build_app(server: MCPServer[Any], allowed_hosts: list[str] | None = None) -> Starlette:
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=allowed_hosts is not None,
        allowed_hosts=allowed_hosts or [],
        allowed_origins=[],
    )
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        transport_security=security,
        host="0.0.0.0",  # noqa: S104 (container service)
    )
