"""HTTP adapters of the gateway (audit, sandbox runner, GitHub) against mocked HTTP: exact paths and auth."""

from __future__ import annotations

import json

import httpx
import pytest

from aiep_mcp.clients import AuditUnavailable, GitHubClient, PlatformAudit, SandboxRunnerClient


async def test_audit_paths_and_auth() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.method == "POST":
            return httpx.Response(201, json={"id": "inv-1"})
        return httpx.Response(200, json={"id": "inv-1"})

    a = PlatformAudit("http://api:8000/", "audit-token", transport=httpx.MockTransport(handler))
    assert await a.start({"tool": "read_file"}) == "inv-1"
    await a.finish("inv-1", {"exit_code": 0})
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/api/v1/internal/tool-invocations"),  # no trailing slash: a redirect would fail closed
        ("PATCH", "/api/v1/internal/tool-invocations/inv-1"),
    ]
    assert seen[0].headers["Authorization"] == "Bearer audit-token"


async def test_audit_errors_are_unavailable() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "/elsewhere"})

    a = PlatformAudit("http://api:8000", "t", transport=httpx.MockTransport(handler))
    with pytest.raises(AuditUnavailable):
        await a.start({})


async def test_sandbox_runner_client() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("/exec"):
            body = json.loads(req.content)
            assert body == {"argv": ["pytest"], "cwd": "/workspace", "timeout_seconds": 30}
            return httpx.Response(
                200,
                json={
                    "exit_code": 0,
                    "stdout": "ok",
                    "stderr": "",
                    "truncated": False,
                    "duration_ms": 5,
                    "timed_out": False,
                },
            )
        return httpx.Response(200, json={})

    c = SandboxRunnerClient("http://runner:8080", "rt", transport=httpx.MockTransport(handler))
    await c.ensure("ws-1")
    out = await c.run("ws-1", ["pytest"], "/workspace", 30)
    await c.destroy("ws-1")
    assert out.exit_code == 0
    assert [(r.method, r.url.path) for r in seen] == [
        ("PUT", "/v1/workspaces/ws-1"),
        ("POST", "/v1/workspaces/ws-1/exec"),
        ("DELETE", "/v1/workspaces/ws-1"),
    ]


async def test_github_pull_request_is_idempotent() -> None:
    prs: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/repos/o/r/pulls":
            assert req.url.params["head"] == "o:ai/x/t"
            return httpx.Response(200, json=prs)
        if req.method == "POST":
            pr = {"number": 4, "html_url": "u", "head": {"sha": "s" * 40}, "state": "open"}
            prs.append(pr)
            return httpx.Response(201, json=pr)
        return httpx.Response(404, json={"message": "nope"})

    g = GitHubClient("t", "https://api.github.test", transport=httpx.MockTransport(handler))
    first = await g.ensure_pull_request("o/r", "ai/x/t", "main", "title", "body")
    again = await g.ensure_pull_request("o/r", "ai/x/t", "main", "title", "body")
    assert (first.number, first.created, again.number, again.created) == (4, True, 4, False)
