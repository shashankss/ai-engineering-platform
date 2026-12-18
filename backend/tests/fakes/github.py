"""Fake GitHub (SourceControl) and fake MCP gateway workspaces for Phase 5 tests (unit tests only)."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.integrations.github.port import CIResult, GitHubError, PullInfo, RepoInfo
from app.integrations.tools.port import ToolsUnavailable

REPO = "owner/app"


@dataclass
class FakeGitHub:
    repos: dict[str, RepoInfo] = field(
        default_factory=lambda: {REPO: RepoInfo(101, REPO, "main", True, True)}
    )
    pulls: dict[tuple[str, int], PullInfo] = field(default_factory=dict)
    ci: dict[str, CIResult] = field(default_factory=dict)
    ci_calls: list[str] = field(default_factory=list)

    def open_pr(self, repo: str, branch: str, sha: str) -> PullInfo:
        """What the gateway's open_pull_request does on GitHub."""
        for pr in self.pulls.values():
            if pr.head_ref == branch:
                return pr
        number = len(self.pulls) + 1
        pr = PullInfo(
            9000 + number,
            number,
            f"https://github.com/{repo}/pull/{number}",
            f"PR {number}",
            "open",
            False,
            branch,
            sha,
            "main",
        )
        self.pulls[(repo, number)] = pr
        return pr

    async def get_repo(self, full_name: str) -> RepoInfo:
        if full_name not in self.repos:
            raise GitHubError("GitHub 404: Not Found", status=404)
        return self.repos[full_name]

    async def get_pull(self, full_name: str, number: int) -> PullInfo:
        if (full_name, number) not in self.pulls:
            raise GitHubError("GitHub 404: Not Found", status=404)
        return self.pulls[(full_name, number)]

    async def ci_status(self, full_name: str, sha: str) -> CIResult:
        self.ci_calls.append(sha)
        return self.ci.get(sha, CIResult("pending", 0, 0))

    async def aclose(self) -> None:
        return None


@dataclass
class FakeWorkspaces:
    prepared: list[tuple[str, str, str, str]] = field(default_factory=list)
    destroyed: list[str] = field(default_factory=list)
    fail: ToolsUnavailable | None = None

    async def prepare(self, key: str, repo: str, base_branch: str, branch: str) -> str:
        if self.fail is not None:
            raise self.fail
        self.prepared.append((key, repo, base_branch, branch))
        return "b" * 40

    async def destroy(self, key: str) -> None:
        self.destroyed.append(key)

    async def aclose(self) -> None:
        return None
