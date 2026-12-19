"""GitHub REST adapter (fine-grained PAT). Read-only use: repository, pull requests, checks and statuses."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

import httpx

from app.integrations.github.port import FAILED, CIResult, GitHubError, PullInfo, RepoInfo, summarize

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

    async def _put(self, path: str, body: dict[str, Any]) -> Any:
        try:
            resp = await self._http.put(path, json=body)
        except httpx.TransportError as exc:
            raise GitHubError(f"GitHub unreachable: {type(exc).__name__}", retryable=True) from exc
        if resp.status_code >= 400:
            try:
                msg = str(resp.json().get("message", ""))[:300]
            except ValueError:
                msg = resp.text[:300]
            # "Base branch was modified" (405): another PR merged a moment ago and GitHub is still recomputing
            # mergeability; a short retry succeeds. A real conflict says something else and is not retried.
            racing = resp.status_code == 405 and "base branch was modified" in msg.lower()
            raise GitHubError(
                f"GitHub {resp.status_code}: {msg}",
                status=resp.status_code,
                retryable=resp.status_code in RETRYABLE or racing,
            )
        return resp.json() if resp.content else None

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

    async def missing_permissions(self, full_name: str, branch: str) -> list[str]:
        missing: list[str] = []
        for path, needed in (
            (f"/repos/{full_name}/branches/{branch}", "contents=read"),
            (f"/repos/{full_name}/pulls?per_page=1", "pull_requests=read"),
            (f"/repos/{full_name}/commits/{branch}/check-runs?per_page=1", "checks=read"),
        ):
            try:
                resp = await self._http.get(path)
            except httpx.TransportError as exc:
                raise GitHubError(f"GitHub unreachable: {type(exc).__name__}", retryable=True) from exc
            if resp.status_code in (403, 404):
                missing.append(resp.headers.get("x-accepted-github-permissions") or needed)
        return missing

    async def pull_files(self, full_name: str, number: int) -> list[dict[str, Any]]:
        files = await self._get(f"/repos/{full_name}/pulls/{number}/files", per_page=100)
        return [
            {
                "filename": f.get("filename", ""),
                "status": f.get("status", "modified"),
                "additions": int(f.get("additions") or 0),
                "deletions": int(f.get("deletions") or 0),
                "patch": str(f.get("patch") or "")[:40_000],
            }
            for f in files
        ]

    async def _check_runs(self, full_name: str, sha: str) -> list[dict[str, Any]] | None:
        """Check runs for a commit, or None when the token lacks Checks: read."""
        try:
            runs = await self._get(f"/repos/{full_name}/commits/{sha}/check-runs", per_page=100)
        except GitHubError as exc:
            if exc.status == 403:
                return None
            raise
        return list(runs.get("check_runs") or [])

    async def _workflow_runs(self, full_name: str, sha: str) -> list[dict[str, Any]]:
        """GitHub Actions runs for a commit as check-run-shaped dicts (fallback without Checks: read)."""
        runs = await self._get(f"/repos/{full_name}/actions/runs", head_sha=sha, per_page=50)
        return [
            {
                "name": r.get("name"),
                "status": r.get("status"),
                "conclusion": r.get("conclusion"),
                "id": r.get("id"),
            }
            for r in runs.get("workflow_runs") or []
        ]

    async def failure_details(self, full_name: str, sha: str, limit: int = 8000) -> str:
        runs = await self._check_runs(full_name, sha)
        if runs is None:  # no Checks: read -> list the failed Actions jobs and steps
            lines: list[str] = []
            for wr in await self._workflow_runs(full_name, sha):
                if wr["conclusion"] not in FAILED:
                    continue
                lines.append(f"Workflow '{wr['name']}' {wr['conclusion']}")
                jobs = await self._get(f"/repos/{full_name}/actions/runs/{wr['id']}/jobs")
                for job in jobs.get("jobs") or []:
                    failed = [s.get("name") for s in job.get("steps") or [] if s.get("conclusion") in FAILED]
                    if job.get("conclusion") in FAILED:
                        lines.append(
                            f"  job '{job.get('name')}' failed at: {', '.join(map(str, failed)) or '?'}"
                        )
            return ("\n".join(lines) or "CI failed (no details were reported).")[:limit]
        lines = []
        for r in runs:
            if r.get("conclusion") not in FAILED:
                continue
            out = r.get("output") or {}
            lines.append(f"Check '{r.get('name')}' {r.get('conclusion')}: {out.get('title') or ''}".strip())
            for part in (out.get("summary"), out.get("text")):
                if part:
                    lines.append(str(part)[:2000])
            if (out.get("annotations_count") or 0) > 0:
                notes = await self._get(f"/repos/{full_name}/check-runs/{r['id']}/annotations", per_page=50)
                for a in notes:
                    where = f"{a.get('path')}:{a.get('start_line')}"
                    lines.append(f"  {where}: {a.get('annotation_level')}: {a.get('message')}")
        text = "\n".join(lines) or "CI failed (no details were reported by the checks)."
        return text[:limit]

    async def commits_ahead(self, full_name: str, base: str, head: str) -> int:
        r = await self._get(f"/repos/{full_name}/compare/{quote(base, safe='')}...{quote(head, safe='')}")
        return int(r["ahead_by"])

    async def merge_pull(self, full_name: str, number: int, sha: str, title: str) -> str:
        r = await self._put(
            f"/repos/{full_name}/pulls/{number}/merge",
            {"sha": sha, "merge_method": "squash", "commit_title": title},
        )
        return str((r or {}).get("sha") or "")

    async def ci_status(self, full_name: str, sha: str) -> CIResult:
        runs = await self._check_runs(full_name, sha)
        if runs is None:  # token without Checks: read: GitHub Actions runs carry the same verdicts
            runs = await self._workflow_runs(full_name, sha)
        status = await self._get(f"/repos/{full_name}/commits/{sha}/status")
        return summarize(runs, list(status.get("statuses") or []))
