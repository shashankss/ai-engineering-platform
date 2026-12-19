"""SourceControl port: what the platform reads from GitHub (repos, pull requests, CI results).

Writes (push, open PR) happen in the MCP gateway on the agent's behalf; the platform only verifies and tracks.
`GitHubClient` is the adapter; unit tests use tests/fakes/github.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

CI = Literal["pending", "success", "failure", "neutral"]


class GitHubError(Exception):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass(frozen=True)
class RepoInfo:
    id: int
    full_name: str
    default_branch: str
    private: bool
    can_push: bool


@dataclass(frozen=True)
class PullInfo:
    id: int
    number: int
    url: str
    title: str
    state: Literal["open", "closed"]
    merged: bool
    head_ref: str
    head_sha: str
    base_ref: str


@dataclass(frozen=True)
class CIResult:
    status: CI
    total: int
    failed: int
    runs: list[dict[str, Any]] = field(default_factory=list)
    check_suite_id: int | None = None


FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale"}


def summarize(check_runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> CIResult:
    """Combine check runs and commit statuses into one CI verdict for a commit.

    pending: nothing reported yet, or something still running; failure: any failed run/status;
    success: everything finished and at least one succeeded; neutral: finished, nothing succeeded or failed.
    """
    runs = [
        {"name": r.get("name"), "status": r.get("status"), "conclusion": r.get("conclusion")}
        for r in check_runs
    ]
    runs += [
        {"name": s.get("context"), "status": "completed", "conclusion": s.get("state")} for s in statuses
    ]
    total = len(runs)
    failed = sum(1 for r in runs if r["conclusion"] in FAILED or r["conclusion"] in ("error",))
    pending = any(r["status"] != "completed" or r["conclusion"] == "pending" for r in runs)
    suite = next((r.get("check_suite", {}).get("id") for r in check_runs if r.get("check_suite")), None)
    if total == 0 or (pending and not failed):
        return CIResult("pending", total, failed, runs, suite)
    if failed:
        return CIResult("failure", total, failed, runs, suite)
    ok = any(r["conclusion"] == "success" for r in runs)
    return CIResult("success" if ok else "neutral", total, failed, runs, suite)


class SourceControl(Protocol):
    async def get_repo(self, full_name: str) -> RepoInfo: ...

    async def get_pull(self, full_name: str, number: int) -> PullInfo: ...

    async def ci_status(self, full_name: str, sha: str) -> CIResult: ...

    async def missing_permissions(self, full_name: str, branch: str) -> list[str]:
        """Repository permissions the token lacks for the agents' work (e.g. "contents=read").

        Fine-grained tokens have no introspection endpoint, and the repo's `permissions` field shows the
        *account's* role, so this probes the read endpoints the platform and the gateway use. Missing write
        access only shows on the first push."""
        ...

    async def pull_files(self, full_name: str, number: int) -> list[dict[str, Any]]:
        """Changed files with their unified diff (`patch`), as GitHub reports them."""
        ...

    async def failure_details(self, full_name: str, sha: str, limit: int = 8000) -> str:
        """What failed in CI for a commit: failed check runs, their output summaries and annotations."""
        ...

    async def commits_ahead(self, full_name: str, base: str, head: str) -> int:
        """How many commits branch `head` has that `base` does not (GitHub's compare `ahead_by`)."""
        ...

    async def merge_pull(self, full_name: str, number: int, sha: str, title: str) -> str:
        """Squash-merge the PR if its head is still `sha`; returns the merge commit sha. Platform-only: agents
        have no merge tool, and the workflow merges only after a recorded human code-review approval."""
        ...

    async def aclose(self) -> None: ...
