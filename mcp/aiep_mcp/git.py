"""Git operations on a workspace, run in the gateway (never in the sandbox).

The work tree (/workspaces/<id>) is shared with the sandbox; the git directory (/gitdirs/<id>) is not, so
code running in the sandbox cannot plant hooks, filters or config that the gateway would execute. Every
command also disables hooks and fsmonitor explicitly. The GitHub token is passed as an HTTP header through
git's environment config (GIT_CONFIG_*), so it is never on a command line, in the remote URL or in
.git/config.
"""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

SAFE_CONFIG = [
    ("core.hooksPath", os.devnull),
    ("core.fsmonitor", "false"),
    ("core.autocrlf", "false"),
    ("core.symlinks", "true"),
    ("credential.helper", ""),
    ("commit.gpgsign", "false"),
    ("tag.gpgsign", "false"),
    ("init.defaultBranch", "main"),
    ("advice.detachedHead", "false"),
    ("safe.directory", "*"),
]


def remove_tree(path: Path) -> None:
    """rmtree that also removes read-only files (git objects are read-only on Windows)."""

    def force(func: Any, p: str, _: BaseException) -> None:
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if path.exists():
        shutil.rmtree(path, onexc=force)


class GitError(Exception):
    def __init__(self, message: str, *, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class GitResult:
    code: int
    out: str
    err: str


class Git:
    def __init__(
        self,
        *,
        token: str,
        base_url: str,
        author_name: str,
        author_email: str,
        allow_file_protocol: bool = False,
    ) -> None:
        self._token = token
        self.base_url = base_url.rstrip("/")
        self.author = (author_name, author_email)
        self.allow_file = allow_file_protocol

    def remote_url(self, repo: str) -> str:
        return f"{self.base_url}/{repo}.git"

    def _env(self, auth: bool) -> dict[str, str]:
        pairs = list(SAFE_CONFIG)
        pairs.append(("protocol.file.allow", "always" if self.allow_file else "never"))
        if auth and self._token:
            basic = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            pairs.append((f"http.{self.base_url}/.extraheader", f"AUTHORIZATION: basic {basic}"))
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", "/tmp"),  # noqa: S108
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": self.author[0],
            "GIT_AUTHOR_EMAIL": self.author[1],
            "GIT_COMMITTER_NAME": self.author[0],
            "GIT_COMMITTER_EMAIL": self.author[1],
            "GIT_CONFIG_COUNT": str(len(pairs)),
        }
        for i, (k, v) in enumerate(pairs):
            env[f"GIT_CONFIG_KEY_{i}"] = k
            env[f"GIT_CONFIG_VALUE_{i}"] = v
        for k in ("SYSTEMROOT", "TEMP", "TMP"):  # Windows dev hosts
            if k in os.environ:
                env[k] = os.environ[k]
        return env

    async def run(
        self,
        *args: str,
        gitdir: Path | None = None,
        worktree: Path | None = None,
        auth: bool = False,
        check: bool = True,
        timeout: float = 300,
    ) -> GitResult:
        argv = ["git"]
        if gitdir is not None:
            argv.append(f"--git-dir={gitdir}")
        if worktree is not None:
            argv.append(f"--work-tree={worktree}")
        argv.extend(args)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._env(auth),
            cwd=str(worktree) if worktree else None,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            proc.kill()
            raise GitError(f"git {args[0]} timed out", code=124) from None
        res = GitResult(
            proc.returncode or 0, out.decode(errors="replace"), self._scrub(err.decode(errors="replace"))
        )
        if check and res.code != 0:
            log.warning("git_failed", cmd=args[0], code=res.code)
            raise GitError(f"git {args[0]} failed: {res.err.strip()[-500:]}", code=res.code)
        return res

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "[REDACTED]") if self._token else text

    # ------------------------------------------------------------------ workspace setup

    async def prepare(self, repo: str, base: str, branch: str, worktree: Path, gitdir: Path) -> str:
        """Clone `repo` at `base` (or continue an existing remote `branch`) and check out `branch`.

        Idempotent: an existing workspace is reused. Returns the HEAD sha.
        """
        if not (gitdir / "HEAD").exists():
            remove_tree(gitdir)
            worktree.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 (local, instant)
            gitdir.parent.mkdir(parents=True, exist_ok=True)
            await self.run("init", "--bare", "--quiet", str(gitdir))
            await self.run("config", "core.bare", "false", gitdir=gitdir)
            await self.run("remote", "add", "origin", self.remote_url(repo), gitdir=gitdir)
        remote_branch = await self.run(
            "ls-remote", "--heads", "origin", branch, gitdir=gitdir, auth=True, check=False
        )
        start = f"origin/{base}"
        if remote_branch.out.strip():
            # A previous attempt pushed this branch: continue from it instead of starting over.
            await self.run(
                "fetch",
                "--quiet",
                "--no-tags",
                "origin",
                f"+{branch}:refs/remotes/origin/{branch}",
                gitdir=gitdir,
                auth=True,
            )
            start = f"origin/{branch}"
        else:
            await self.run(
                "fetch",
                "--quiet",
                "--no-tags",
                "origin",
                f"+{base}:refs/remotes/origin/{base}",
                gitdir=gitdir,
                auth=True,
            )
        current = await self.run("symbolic-ref", "--quiet", "--short", "HEAD", gitdir=gitdir, check=False)
        if current.out.strip() != branch:
            await self.run("checkout", "--quiet", "-f", "-B", branch, start, gitdir=gitdir, worktree=worktree)
        return await self.head(gitdir)

    async def head(self, gitdir: Path) -> str:
        return (await self.run("rev-parse", "HEAD", gitdir=gitdir)).out.strip()

    # ------------------------------------------------------------------ tools

    async def status(self, gitdir: Path, worktree: Path) -> list[str]:
        r = await self.run(
            "status", "--porcelain=v1", "--untracked-files=all", gitdir=gitdir, worktree=worktree
        )
        return [line for line in r.out.splitlines() if line.strip()]

    async def diff(self, gitdir: Path, worktree: Path, limit: int) -> tuple[str, str, bool]:
        await self.run("add", "--all", gitdir=gitdir, worktree=worktree)
        stat = (await self.run("diff", "--cached", "--stat", gitdir=gitdir, worktree=worktree)).out
        patch = (await self.run("diff", "--cached", gitdir=gitdir, worktree=worktree)).out
        return stat, patch[:limit], len(patch) > limit

    async def commit(self, gitdir: Path, worktree: Path, message: str) -> tuple[str, list[str], bool]:
        """Stage everything and commit. Returns (sha, files, created); nothing to commit -> created False."""
        await self.run("add", "--all", gitdir=gitdir, worktree=worktree)
        files = (
            await self.run("diff", "--cached", "--name-only", gitdir=gitdir, worktree=worktree)
        ).out.split()
        if not files:
            return await self.head(gitdir), [], False
        await self.run("commit", "--quiet", "--no-verify", "-m", message, gitdir=gitdir, worktree=worktree)
        return await self.head(gitdir), files, True

    async def push(self, gitdir: Path, branch: str) -> str:
        # Never forced: a non-fast-forward push fails instead of rewriting history.
        await self.run("push", "--quiet", "origin", f"HEAD:refs/heads/{branch}", gitdir=gitdir, auth=True)
        return await self.head(gitdir)

    async def ahead(self, gitdir: Path, base: str) -> int | None:
        """Commits on HEAD that are not on the remote base branch; None when that cannot be told.

        The base is fetched first: a workspace that continued a pushed task branch never fetched it, and the
        base may have moved since (e.g. an earlier task was merged). Callers must treat None as "unknown",
        never as 0."""
        try:
            fetched = await self.run(
                "fetch",
                "--quiet",
                "--no-tags",
                "origin",
                f"+{base}:refs/remotes/origin/{base}",
                gitdir=gitdir,
                auth=True,
                check=False,
            )
            if fetched.code != 0:
                return None
            r = await self.run("rev-list", "--count", f"origin/{base}..HEAD", gitdir=gitdir, check=False)
            return int(r.out.strip()) if r.code == 0 else None
        except (GitError, ValueError):  # a timeout or odd output: unknown, not "no commits"
            return None

    async def changed_since(self, gitdir: Path, base: str) -> list[str]:
        r = await self.run("diff", "--name-only", f"origin/{base}...HEAD", gitdir=gitdir, check=False)
        return r.out.split()
