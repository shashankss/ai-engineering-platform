"""Outbound clients of the gateway: GitHub REST, the sandbox runner, and the platform's tool audit API.

Each is a small Protocol (port) with one HTTP adapter; tests use fakes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

# --------------------------------------------------------------------------- GitHub


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


@dataclass(frozen=True)
class PullRequestInfo:
    number: int
    url: str
    head_sha: str
    state: str
    created: bool


class GitHubPort(Protocol):
    async def ensure_pull_request(
        self, repo: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo: ...

    async def checks(self, repo: str, sha: str) -> dict[str, Any]: ...


class GitHubClient:
    def __init__(self, token: str, base_url: str = "https://api.github.com", transport: Any = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=30,
            transport=transport,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "aiep-mcp-gateway",
            },
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _req(self, method: str, path: str, **kw: Any) -> Any:
        resp = await self._http.request(method, path, **kw)
        if resp.status_code >= 400:
            try:
                msg = str(resp.json().get("message", ""))
            except ValueError:
                msg = resp.text[:200]
            raise GitHubError(resp.status_code, msg[:300])
        return resp.json() if resp.content else None

    async def ensure_pull_request(
        self, repo: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo:
        """Open a PR for head -> base, or return the open one (idempotent on retries)."""
        owner = repo.split("/", 1)[0]
        existing = await self._req(
            "GET", f"/repos/{repo}/pulls", params={"head": f"{owner}:{head}", "state": "open"}
        )
        if existing:
            pr = existing[0]
            return PullRequestInfo(pr["number"], pr["html_url"], pr["head"]["sha"], pr["state"], False)
        try:
            pr = await self._req(
                "POST",
                f"/repos/{repo}/pulls",
                json={
                    "title": title,
                    "head": head,
                    "base": base,
                    "body": body,
                    "maintainer_can_modify": False,
                },
            )
        except GitHubError as exc:
            if exc.status != 422:  # 422: a PR already exists (raced) -> look it up again
                raise
            again = await self._req(
                "GET", f"/repos/{repo}/pulls", params={"head": f"{owner}:{head}", "state": "open"}
            )
            if not again:
                raise
            pr = again[0]
            return PullRequestInfo(pr["number"], pr["html_url"], pr["head"]["sha"], pr["state"], False)
        return PullRequestInfo(pr["number"], pr["html_url"], pr["head"]["sha"], pr["state"], True)

    async def checks(self, repo: str, sha: str) -> dict[str, Any]:
        runs = await self._req("GET", f"/repos/{repo}/commits/{sha}/check-runs", params={"per_page": 100})
        return {
            "total": runs.get("total_count", 0),
            "runs": [
                {"name": r["name"], "status": r["status"], "conclusion": r.get("conclusion")}
                for r in runs.get("check_runs", [])
            ],
        }


# --------------------------------------------------------------------------- sandbox runner


@dataclass(frozen=True)
class CommandOutput:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    duration_ms: int
    timed_out: bool


class SandboxPort(Protocol):
    async def ensure(self, workspace_id: str) -> None: ...

    async def run(self, workspace_id: str, argv: list[str], cwd: str, timeout: int) -> CommandOutput: ...

    async def destroy(self, workspace_id: str) -> None: ...


class SandboxRunnerClient:
    def __init__(self, base_url: str, token: str, transport: Any = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, read=None),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def ensure(self, workspace_id: str) -> None:
        (await self._http.put(f"/v1/workspaces/{workspace_id}")).raise_for_status()

    async def run(self, workspace_id: str, argv: list[str], cwd: str, timeout: int) -> CommandOutput:
        resp = await self._http.post(
            f"/v1/workspaces/{workspace_id}/exec",
            json={"argv": argv, "cwd": cwd, "timeout_seconds": timeout},
            timeout=timeout + 60,
        )
        resp.raise_for_status()
        return CommandOutput(**resp.json())

    async def destroy(self, workspace_id: str) -> None:
        (await self._http.delete(f"/v1/workspaces/{workspace_id}")).raise_for_status()


# --------------------------------------------------------------------------- audit


class AuditPort(Protocol):
    async def start(self, record: dict[str, Any]) -> str: ...

    async def finish(self, invocation_id: str, result: dict[str, Any]) -> None: ...


class AuditUnavailable(Exception):
    pass


class PlatformAudit:
    """Records tool calls in the platform's `tool_invocations` (internal API, token-authenticated)."""

    def __init__(self, base_url: str, token: str, transport: Any = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/api/v1/internal",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def start(self, record: dict[str, Any]) -> str:
        try:
            resp = await self._http.post("/tool-invocations", json=record)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise AuditUnavailable(type(exc).__name__) from exc
        return str(resp.json()["id"])

    async def finish(self, invocation_id: str, result: dict[str, Any]) -> None:
        try:
            (await self._http.patch(f"/tool-invocations/{invocation_id}", json=result)).raise_for_status()
        except httpx.HTTPError as exc:
            raise AuditUnavailable(type(exc).__name__) from exc


class MemoryAudit:
    """In-memory audit (tests and local runs without a platform)."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}

    async def start(self, record: dict[str, Any]) -> str:
        rid = str(uuid.uuid4())
        self.records[rid] = dict(record)
        return rid

    async def finish(self, invocation_id: str, result: dict[str, Any]) -> None:
        self.records[invocation_id].update(result)
