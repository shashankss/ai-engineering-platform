"""The MCP wire: a real MCP client over streamable HTTP (in-process ASGI), bearer tool tokens, admin API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import httpx2
import pytest
from aiep_contracts import development as dev
from aiep_contracts.tooltoken import mint
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette

from aiep_mcp.server import build_app, build_server
from tests.conftest import ADMIN, REPO, SECRET, Env


@pytest.fixture
def app(env: Env) -> Starlette:
    return build_app(build_server(env.service, SECRET, ADMIN))


@asynccontextmanager
async def mcp_client(app: Starlette, token: str | None) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with app.router.lifespan_context(app):
        http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers, timeout=30)
        async with http, Client(streamable_http_client("http://gw/mcp", http_client=http)) as client:
            yield client


def _data(result: Any) -> dict[str, Any]:
    assert not result.is_error, result.content
    return dict(result.structured_content or {})


async def test_tools_over_mcp(env: Env, app: Starlette) -> None:
    await env.service.prepare("ws-1", REPO, "main", "ai/demo/t-1")
    token = mint(SECRET, env.claims())
    async with mcp_client(app, token) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {
            dev.TOOL_READ_FILE,
            dev.TOOL_WRITE_FILE,
            dev.TOOL_DELETE_FILE,
            dev.TOOL_LIST_DIR,
            dev.TOOL_SEARCH,
            dev.TOOL_RUN_COMMAND,
            dev.TOOL_GIT_STATUS,
            dev.TOOL_GIT_DIFF,
            dev.TOOL_GIT_COMMIT,
            dev.TOOL_PUSH,
            dev.TOOL_OPEN_PR,
            dev.TOOL_GET_CHECKS,
        }
        assert "merge" not in " ".join(names)  # agents cannot merge
        w = _data(await client.call_tool("write_file", {"path": "hello.py", "content": "print('hi')\n"}))
        assert w["path"] == "hello.py"
        r = _data(await client.call_tool("read_file", {"path": "hello.py"}))
        assert r["content"] == "print('hi')\n"
        run = _data(await client.call_tool("run_command", {"argv": ["pytest", "-q"]}))
        assert run["exit_code"] == 0
        denied = await client.call_tool("read_file", {"path": "../secrets"})
        assert denied.is_error
        assert "denied by policy" in str(denied.content)
    assert [r["decision"] for r in env.audit.records.values()] == ["allowed", "allowed", "allowed", "denied"]


@pytest.mark.parametrize("token", [None, "garbage", "aiep1.e30.AAAA"])
async def test_tool_calls_need_a_valid_token(env: Env, app: Starlette, token: str | None) -> None:
    async with mcp_client(app, token) as client:
        result = await client.call_tool("list_dir", {})
        assert result.is_error
        assert "unauthorized" in str(result.content)
    assert env.audit.records == {}


async def test_admin_api(env: Env, app: Starlette) -> None:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as c,
    ):
        body = {"workspace_id": "ws-9", "repo": REPO, "base_branch": "main", "branch": "ai/demo/t-9"}
        assert (await c.post("/admin/workspaces", json=body)).status_code == 401
        h = {"Authorization": f"Bearer {ADMIN}"}
        r = await c.post("/admin/workspaces", json=body, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["branch"] == "ai/demo/t-9"
        bad = await c.post("/admin/workspaces", json={**body, "workspace_id": "../x"}, headers=h)
        assert bad.status_code == 422
        assert (await c.delete("/admin/workspaces/ws-9", headers=h)).json() == {"destroyed": True}
        assert (await c.get("/health")).json() == {"status": "ok"}
