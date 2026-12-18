from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from aiep_contracts.tooltoken import ToolTokenClaims

from aiep_mcp.clients import CommandOutput, MemoryAudit, PullRequestInfo
from aiep_mcp.config import GatewaySettings
from aiep_mcp.git import Git
from aiep_mcp.tools import ToolService

SECRET = "s" * 40
ADMIN = "a" * 40
REPO = "owner/app"


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare repo standing in for GitHub: <tmp>/remotes/owner/app.git with one commit on main."""
    seed = tmp_path / "seed"
    seed.mkdir()
    git("init", "-q", cwd=seed)
    (seed / "README.md").write_text("# app\n")
    (seed / "app.py").write_text("def add(a, b):\n    return a + b\n")
    git("add", ".", cwd=seed)
    git("commit", "-q", "-m", "init", cwd=seed)
    bare = tmp_path / "remotes" / "owner" / "app.git"
    bare.parent.mkdir(parents=True)
    git("clone", "-q", "--bare", str(seed), str(bare))
    return bare


@dataclass
class FakeSandbox:
    calls: list[tuple[str, list[str], str, int]] = field(default_factory=list)
    ensured: list[str] = field(default_factory=list)
    destroyed: list[str] = field(default_factory=list)
    exit_code: int = 0

    async def ensure(self, workspace_id: str) -> None:
        self.ensured.append(workspace_id)

    async def run(self, workspace_id: str, argv: list[str], cwd: str, timeout: int) -> CommandOutput:
        self.calls.append((workspace_id, argv, cwd, timeout))
        return CommandOutput(self.exit_code, "1 passed\n", "", False, 12, False)

    async def destroy(self, workspace_id: str) -> None:
        self.destroyed.append(workspace_id)


@dataclass
class FakeGitHub:
    prs: dict[str, PullRequestInfo] = field(default_factory=dict)
    remote: Path | None = None

    async def ensure_pull_request(
        self, repo: str, head: str, base: str, title: str, body: str
    ) -> PullRequestInfo:
        assert self.remote is not None
        sha = git("rev-parse", f"refs/heads/{head}", cwd=self.remote)
        if head in self.prs:
            pr = self.prs[head]
            return PullRequestInfo(pr.number, pr.url, sha, "open", False)
        pr = PullRequestInfo(
            len(self.prs) + 1, f"https://github.test/{repo}/pull/{len(self.prs) + 1}", sha, "open", True
        )
        self.prs[head] = pr
        return pr

    async def checks(self, repo: str, sha: str) -> dict[str, Any]:
        return {"total": 1, "runs": [{"name": "test", "status": "completed", "conclusion": "success"}]}


class BrokenAudit(MemoryAudit):
    async def start(self, record: dict[str, Any]) -> str:
        from aiep_mcp.clients import AuditUnavailable

        raise AuditUnavailable("down")


@dataclass
class Env:
    service: ToolService
    sandbox: FakeSandbox
    github: FakeGitHub
    audit: MemoryAudit
    remote: Path
    settings: GatewaySettings

    def claims(self, **kw: Any) -> ToolTokenClaims:
        base: dict[str, Any] = {
            "workspace_id": "ws-1",
            "project_id": "p-1",
            "execution_id": "e-1",
            "agent": "engineering-agent",
            "repo": REPO,
            "branch": "ai/demo/t-1",
            "base_branch": "main",
            "branch_prefix": "ai/demo/",
            "exp": int(time.time()) + 600,
        }
        base.update(kw)
        return ToolTokenClaims.model_validate(base)


@pytest.fixture
def env(tmp_path: Path, remote: Path) -> Env:
    settings = GatewaySettings(
        _env_file=None,
        workspaces_root=str(tmp_path / "workspaces"),
        gitdirs_root=str(tmp_path / "gitdirs"),
        github_git_url=(tmp_path / "remotes").as_uri(),
        git_allow_file_protocol=True,
        mcp_token_secret=SECRET,
        mcp_admin_token=ADMIN,
    )
    sandbox, github, audit = FakeSandbox(), FakeGitHub(remote=remote), MemoryAudit()
    g = Git(
        token="ghp_test_token_value",
        base_url=settings.github_git_url,
        author_name="AIEP Engineering Agent",
        author_email="aiep-agent@users.noreply.github.com",
        allow_file_protocol=True,
    )
    return Env(ToolService(settings, g, github, sandbox, audit), sandbox, github, audit, remote, settings)
