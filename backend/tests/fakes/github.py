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
    merged: list[tuple[int, str]] = field(default_factory=list)
    merge_error: GitHubError | None = None
    failures: dict[str, str] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    ahead: dict[str, int] = field(default_factory=dict)  # branch -> commits beyond the base (default 1)

    def open_pr(self, repo: str, branch: str, sha: str) -> PullInfo:
        """What the gateway's push + open_pull_request do on GitHub: a new commit moves the PR head."""
        for key, pr in self.pulls.items():
            if pr.head_ref == branch:
                if pr.head_sha != sha:
                    pr = PullInfo(
                        pr.id, pr.number, pr.url, pr.title, pr.state, pr.merged, branch, sha, pr.base_ref
                    )
                    self.pulls[key] = pr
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

    async def missing_permissions(self, full_name: str, branch: str) -> list[str]:
        return list(self.missing)

    async def pull_files(self, full_name: str, number: int) -> list[dict[str, object]]:
        return [
            {
                "filename": "app/models.py",
                "status": "added",
                "additions": 4,
                "deletions": 0,
                "patch": "+class Task: ...",
            }
        ]

    async def failure_details(self, full_name: str, sha: str, limit: int = 8000) -> str:
        return self.failures.get(
            sha, "Check 'test' failure: 1 failed\n  tests/test_models.py:3: failure: assert 1 == 2"
        )

    async def commits_ahead(self, full_name: str, base: str, head: str) -> int:
        return self.ahead.get(head, 1)

    async def merge_pull(self, full_name: str, number: int, sha: str, title: str) -> str:
        if self.merge_error is not None:
            err, self.merge_error = self.merge_error, None
            raise err
        pr = self.pulls[(full_name, number)]
        assert pr.head_sha == sha, "merge must be pinned to the approved head"
        self.pulls[(full_name, number)] = PullInfo(
            pr.id, pr.number, pr.url, pr.title, "closed", True, pr.head_ref, sha, pr.base_ref
        )
        self.merged.append((number, sha))
        return "m" * 40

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
