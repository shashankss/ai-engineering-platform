"""GitHub REST adapter (fine-grained PAT). Read-only use: repository, pull requests, checks and statuses."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.integrations.github.port import CIResult, GitHubError, PullInfo, RepoInfo, summarize

RETRYABLE = {429, 500, 502, 503, 504}


class GitHubClient:
    def __init__(
        self,
        token: str,
        base_url: str = "https://api.github.com",
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_attempts: int = 3,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=30,
            transport=transport,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "aiep-platform",
            },
        )
        self._attempts = max_attempts

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, **params: Any) -> Any:
        last: GitHubError | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                resp = await self._http.get(path, params=params or None)
            except httpx.TransportError as exc:
                last = GitHubError(f"GitHub unreachable: {type(exc).__name__}", retryable=True)
            else:
                if resp.status_code < 400:
                    return resp.json()
                try:
                    msg = str(resp.json().get("message", ""))[:300]
                except ValueError:
                    msg = resp.text[:300]
                limited = resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0"
                retryable = resp.status_code in RETRYABLE or limited
                last = GitHubError(
                    f"GitHub {resp.status_code}: {msg}", status=resp.status_code, retryable=retryable
                )
                if not retryable:
                    raise last
            if attempt < self._attempts:
                await asyncio.sleep(0.5 * 2**attempt)
        assert last is not None
        raise last

    async def get_repo(self, full_name: str) -> RepoInfo:
        r = await self._get(f"/repos/{full_name}")
        perms = r.get("permissions") or {}
        return RepoInfo(
            id=int(r["id"]),
            full_name=str(r["full_name"]),
            default_branch=str(r.get("default_branch") or "main"),
            private=bool(r.get("private")),
            can_push=bool(perms.get("push", perms.get("admin", False))),
        )

    async def get_pull(self, full_name: str, number: int) -> PullInfo:
        r = await self._get(f"/repos/{full_name}/pulls/{number}")
        return PullInfo(
            id=int(r["id"]),
            number=int(r["number"]),
            url=str(r["html_url"]),
            title=str(r.get("title") or ""),
            state="open" if r.get("state") == "open" else "closed",
            merged=bool(r.get("merged")),
            head_ref=str(r["head"]["ref"]),
            head_sha=str(r["head"]["sha"]),
            base_ref=str(r["base"]["ref"]),
        )

    async def ci_status(self, full_name: str, sha: str) -> CIResult:
        runs = await self._get(f"/repos/{full_name}/commits/{sha}/check-runs", per_page=100)
        status = await self._get(f"/repos/{full_name}/commits/{sha}/status")
        return summarize(list(runs.get("check_runs") or []), list(status.get("statuses") or []))
