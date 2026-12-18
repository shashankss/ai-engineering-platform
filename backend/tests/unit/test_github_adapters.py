"""GitHub REST adapter and MCP gateway workspace adapter against mocked HTTP."""

from __future__ import annotations

import json

import httpx
import pytest

from app.integrations.github.client import GitHubClient
from app.integrations.github.port import GitHubError
from app.integrations.tools.http import GatewayWorkspaces
from app.integrations.tools.port import ToolsUnavailable


def gh(handler: object, attempts: int = 3) -> GitHubClient:
    return GitHubClient(
        "ghp_x", "https://api.github.test", transport=httpx.MockTransport(handler), max_attempts=attempts
    )  # type: ignore[arg-type]


async def test_repo_pull_and_ci() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        path = req.url.path
        if path == "/repos/o/r":
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "full_name": "o/r",
                    "default_branch": "main",
                    "private": True,
                    "permissions": {"push": True},
                },
            )
        if path == "/repos/o/r/pulls/3":
            return httpx.Response(
                200,
                json={
                    "id": 33,
                    "number": 3,
                    "html_url": "u",
                    "title": "t",
                    "state": "open",
                    "merged": False,
                    "head": {"ref": "ai/x/t", "sha": "s" * 40},
                    "base": {"ref": "main"},
                },
            )
        if path.endswith("/check-runs"):
            return httpx.Response(
                200,
                json={
                    "check_runs": [
                        {
                            "name": "test",
                            "status": "completed",
                            "conclusion": "success",
                            "check_suite": {"id": 9},
                        }
                    ]
                },
            )
        if path.endswith("/status"):
            return httpx.Response(200, json={"statuses": []})
        return httpx.Response(404, json={"message": "Not Found"})

    c = gh(handler)
    repo = await c.get_repo("o/r")
    assert (repo.id, repo.default_branch, repo.can_push) == (1, "main", True)
    pr = await c.get_pull("o/r", 3)
    assert (pr.id, pr.head_ref, pr.state, pr.merged) == (33, "ai/x/t", "open", False)
    ci = await c.ci_status("o/r", "s" * 40)
    assert (ci.status, ci.total, ci.check_suite_id) == ("success", 1, 9)
    assert seen[0].headers["Authorization"] == "Bearer ghp_x"
    assert seen[0].headers["X-GitHub-Api-Version"] == "2022-11-28"
    with pytest.raises(GitHubError) as err:
        await c.get_repo("o/missing")
    assert (err.value.status, err.value.retryable) == (404, False)
    await c.aclose()


async def test_missing_permissions_probe() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "/branches/" in req.url.path or req.url.path.endswith("/pulls"):
            perm = "contents=read" if "/branches/" in req.url.path else "pull_requests=read"
            return httpx.Response(
                403,
                json={"message": "Resource not accessible by personal access token"},
                headers={"x-accepted-github-permissions": perm},
            )
        return httpx.Response(200, json={"check_runs": []})

    assert await gh(handler).missing_permissions("o/r", "main") == ["contents=read", "pull_requests=read"]
    assert await gh(lambda r: httpx.Response(200, json={})).missing_permissions("o/r", "main") == []


async def test_ci_falls_back_to_actions_without_checks_read() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/check-runs"):
            return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
        if path.endswith("/actions/runs"):
            assert req.url.params["head_sha"] == "s" * 40
            return httpx.Response(
                200,
                json={
                    "workflow_runs": [{"id": 5, "name": "ci", "status": "completed", "conclusion": "failure"}]
                },
            )
        if path.endswith("/runs/5/jobs"):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "name": "test",
                            "conclusion": "failure",
                            "steps": [{"name": "Run pytest -q", "conclusion": "failure"}],
                        }
                    ]
                },
            )
        if path.endswith("/status"):
            return httpx.Response(200, json={"statuses": []})
        return httpx.Response(404, json={"message": "nope"})

    c = gh(handler)
    ci = await c.ci_status("o/r", "s" * 40)
    assert (ci.status, ci.total, ci.failed) == ("failure", 1, 1)
    details = await c.failure_details("o/r", "s" * 40)
    assert "job 'test' failed at: Run pytest -q" in details


async def test_merge_race_is_retryable_but_conflicts_are_not() -> None:
    answers = iter(
        [
            httpx.Response(
                405, json={"message": "Base branch was modified. Review and try the merge again."}
            ),
            httpx.Response(405, json={"message": "Pull Request is not mergeable"}),
        ]
    )
    c = gh(lambda r: next(answers))
    with pytest.raises(GitHubError) as race:
        await c.merge_pull("o/r", 1, "s" * 40, "t")
    assert race.value.retryable is True
    with pytest.raises(GitHubError) as conflict:
        await c.merge_pull("o/r", 1, "s" * 40, "t")
    assert conflict.value.retryable is False


async def test_retries_server_errors_and_rate_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.integrations.github.client as mod

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    calls = {"n": 0}

    def flaky(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(502, json={"message": "bad gateway"})
        if calls["n"] == 2:
            return httpx.Response(
                403, json={"message": "rate limited"}, headers={"x-ratelimit-remaining": "0"}
            )
        return httpx.Response(
            200,
            json={
                "id": 1,
                "full_name": "o/r",
                "default_branch": "main",
                "private": False,
                "permissions": {"push": False},
            },
        )

    assert (await gh(flaky).get_repo("o/r")).can_push is False
    assert calls["n"] == 3

    def down(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "down"})

    with pytest.raises(GitHubError) as err:
        await gh(down, attempts=2).get_repo("o/r")
    assert err.value.retryable is True


async def test_gateway_workspaces() -> None:
    sent: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        if req.method == "POST":
            body = json.loads(req.content)
            if body["branch"] == "bad":
                return httpx.Response(422, json={"detail": "invalid branch"})
            if body["branch"] == "boom":
                return httpx.Response(502, json={"detail": "clone failed"})
            return httpx.Response(200, json={"head_sha": "h" * 40, "branch": body["branch"]})
        return httpx.Response(200, json={"destroyed": True})

    w = GatewayWorkspaces("http://gw:8080", "admin-token", transport=httpx.MockTransport(handler))
    assert await w.prepare("ws-1", "o/r", "main", "ai/x/t") == "h" * 40
    assert sent[0].headers["Authorization"] == "Bearer admin-token"
    with pytest.raises(ToolsUnavailable) as err:
        await w.prepare("ws-1", "o/r", "main", "bad")
    assert err.value.retryable is False
    with pytest.raises(ToolsUnavailable) as err:
        await w.prepare("ws-1", "o/r", "main", "boom")
    assert err.value.retryable is True
    await w.destroy("ws-1")
    assert sent[-1].method == "DELETE"
    await w.aclose()
