"""Tool implementations behind the MCP server: fs, terminal, git and github, each policy-checked and audited.

Every call goes through `ToolService.call()`:
  1. the per-execution token was already verified (claims identify workspace, branch, execution, agent)
  2. the policy gate decides allow / deny
  3. the decision is recorded on the platform (`tool_invocations`) BEFORE anything runs; if the audit is
     unavailable the call is refused, so no tool call goes unrecorded
  4. the tool runs; its exit code, duration and a short result summary complete the record
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import structlog
from aiep_contracts import development as dev
from aiep_contracts.tooltoken import ToolTokenClaims

from aiep_mcp.clients import AuditPort, AuditUnavailable, GitHubError, GitHubPort, SandboxPort
from aiep_mcp.config import GatewaySettings
from aiep_mcp.git import Git, GitError, remove_tree
from aiep_mcp.policy import (
    PolicyDenied,
    check_command,
    check_cwd,
    check_pull_request,
    check_push,
    relative,
    resolve,
)

log = structlog.get_logger(__name__)
WORKSPACE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SERVERS = {
    dev.TOOL_READ_FILE: "fs",
    dev.TOOL_WRITE_FILE: "fs",
    dev.TOOL_DELETE_FILE: "fs",
    dev.TOOL_LIST_DIR: "fs",
    dev.TOOL_SEARCH: "fs",
    dev.TOOL_RUN_COMMAND: "terminal",
    dev.TOOL_GIT_STATUS: "git",
    dev.TOOL_GIT_DIFF: "git",
    dev.TOOL_GIT_COMMIT: "git",
    dev.TOOL_PUSH: "github",
    dev.TOOL_OPEN_PR: "github",
    dev.TOOL_GET_CHECKS: "github",
}
MAX_LIST = 1000
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", "dist"}


class ToolFailure(Exception):
    """The tool ran (or tried to) and failed; the message is returned to the agent."""


def _digest(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()


def redact(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """What the audit keeps of the arguments: file contents and PR bodies only as size + hash."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        if k in ("content", "body") and isinstance(v, str):
            out[k] = {"bytes": len(v.encode()), "sha256": hashlib.sha256(v.encode()).hexdigest()[:16]}
        elif isinstance(v, str):
            out[k] = v[:300]
        elif isinstance(v, list):
            out[k] = [str(x)[:200] for x in v[:50]]
        else:
            out[k] = v
    return out


def _tail(text: str, limit: int) -> str:
    return text if len(text) <= limit else "…" + text[-limit:]


class ToolService:
    def __init__(
        self,
        settings: GatewaySettings,
        git: Git,
        github: GitHubPort,
        sandbox: SandboxPort,
        audit: AuditPort,
    ) -> None:
        self.s = settings
        self.git = git
        self.github = github
        self.sandbox = sandbox
        self.audit = audit
        self.root = Path(settings.workspaces_root)
        self.gitroot = Path(settings.gitdirs_root)

    # ------------------------------------------------------------------ workspaces (admin API)

    def worktree(self, workspace_id: str) -> Path:
        if not WORKSPACE_ID.match(workspace_id):
            raise PolicyDenied("invalid workspace id")
        return self.root / workspace_id

    def gitdir(self, workspace_id: str) -> Path:
        return self.gitroot / self.worktree(workspace_id).name

    async def prepare(self, workspace_id: str, repo: str, base: str, branch: str) -> dict[str, Any]:
        wt, gd = self.worktree(workspace_id), self.gitdir(workspace_id)
        head = await self.git.prepare(repo, base, branch, wt, gd)
        await self.sandbox.ensure(workspace_id)
        log.info("workspace_prepared", workspace_id=workspace_id, repo=repo, branch=branch)
        return {"workspace_id": workspace_id, "head_sha": head, "branch": branch}

    async def destroy(self, workspace_id: str) -> None:
        wt, gd = self.worktree(workspace_id), self.gitdir(workspace_id)
        await self.sandbox.destroy(workspace_id)
        for p in (wt, gd):
            remove_tree(p)
        log.info("workspace_destroyed", workspace_id=workspace_id)

    # ------------------------------------------------------------------ dispatch

    async def call(self, claims: ToolTokenClaims, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        impl: Callable[[ToolTokenClaims, dict[str, Any]], Awaitable[dict[str, Any]]] | None = getattr(
            self, f"_t_{tool}", None
        )
        if tool not in SERVERS or impl is None:
            raise ToolFailure(f"unknown tool {tool}")
        record = {
            "execution_id": claims.execution_id,
            "project_id": claims.project_id,
            "workspace_id": claims.workspace_id,
            "agent": claims.agent,
            "server": SERVERS[tool],
            "tool": tool,
            "args_digest": _digest(args),
            "args_redacted": redact(tool, args),
        }
        denied: PolicyDenied | None = None
        try:
            self._precheck(claims, tool, args)
        except PolicyDenied as exc:
            denied = exc
        try:
            inv = await self.audit.start(
                {
                    **record,
                    "decision": "denied" if denied else "allowed",
                    "reason": str(denied) if denied else None,
                }
            )
        except AuditUnavailable as exc:
            log.warning("tool_audit_unavailable", tool=tool, error=str(exc))
            raise ToolFailure("tool audit is unavailable; the call was not run") from exc
        if denied:
            log.info("tool_denied", tool=tool, workspace_id=claims.workspace_id, reason=str(denied))
            raise denied
        started = time.monotonic()
        try:
            result = await impl(claims, args)
        except (PolicyDenied, ToolFailure, GitError, GitHubError, OSError, ValueError) as exc:
            await self._finish(inv, 1, started, None, f"{type(exc).__name__}: {exc}")
            if isinstance(exc, PolicyDenied | ToolFailure):
                raise
            raise ToolFailure(str(exc)[:1000]) from exc
        code = int(result.get("exit_code", 0)) if tool == dev.TOOL_RUN_COMMAND else 0
        await self._finish(inv, code, started, result, None)
        return result

    async def _finish(
        self, inv: str, code: int, started: float, result: dict[str, Any] | None, error: str | None
    ) -> None:
        summary = json.dumps(_summary(result), default=str)[:2000] if result is not None else None
        try:
            await self.audit.finish(
                inv,
                {
                    "exit_code": code,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "result_summary": summary,
                    "error": error[:2000] if error else None,
                },
            )
        except AuditUnavailable as exc:  # the call is already recorded as started; keep the result
            log.warning("tool_audit_finish_failed", invocation=inv, error=str(exc))

    def _precheck(self, claims: ToolTokenClaims, tool: str, args: dict[str, Any]) -> None:
        """Policy decisions that need no I/O, so a denial is recorded as such."""
        root = self.worktree(claims.workspace_id)
        if tool in (dev.TOOL_READ_FILE, dev.TOOL_DELETE_FILE):
            resolve(root, str(args.get("path", "")))
        elif tool == dev.TOOL_WRITE_FILE:
            resolve(root, str(args.get("path", "")), for_write=True)
            if len(str(args.get("content", "")).encode()) > self.s.max_write_bytes:
                raise PolicyDenied(f"file content exceeds {self.s.max_write_bytes} bytes")
        elif tool in (dev.TOOL_LIST_DIR, dev.TOOL_SEARCH):
            resolve(root, str(args.get("path", ".")))
        elif tool == dev.TOOL_RUN_COMMAND:
            argv = args.get("argv")
            check_command(argv if isinstance(argv, list) else [], self.s.commands())
            check_cwd(str(args.get("cwd", ".")))
        elif tool == dev.TOOL_PUSH:
            check_push(claims, claims.branch, self.s.protected())
        elif tool == dev.TOOL_OPEN_PR:
            check_pull_request(claims, claims.branch, claims.base_branch, self.s.protected())

    # ------------------------------------------------------------------ fs

    async def _t_read_file(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        root = self.worktree(c.workspace_id)
        path = resolve(root, str(a["path"]), must_exist=True)
        if not path.is_file():
            raise ToolFailure(f"{a['path']} is not a file")
        data = path.read_bytes()
        if b"\x00" in data[:8000]:
            raise ToolFailure(f"{a['path']} looks like a binary file")
        text = data[: self.s.max_read_bytes].decode(errors="replace")
        return {
            "path": relative(root, path),
            "content": text,
            "size": len(data),
            "truncated": len(data) > len(text),
        }

    async def _t_write_file(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        root = self.worktree(c.workspace_id)
        path = resolve(root, str(a["path"]), for_write=True)
        if path.is_dir():
            raise ToolFailure(f"{a['path']} is a directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        content = str(a.get("content", ""))
        existed = path.exists()
        path.write_text(content, encoding="utf-8", newline="")
        return {"path": relative(root, path), "bytes": len(content.encode()), "created": not existed}

    async def _t_delete_file(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        root = self.worktree(c.workspace_id)
        path = resolve(root, str(a["path"]), must_exist=True, for_write=True)
        if not path.is_file():
            raise ToolFailure(f"{a['path']} is not a file")
        path.unlink()
        return {"path": relative(root, path), "deleted": True}

    async def _t_list_dir(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        root = self.worktree(c.workspace_id)
        base = resolve(root, str(a.get("path", ".")), must_exist=True)
        recursive = bool(a.get("recursive", False))
        entries: list[dict[str, Any]] = []
        for p in self._walk(base, recursive):
            entries.append(
                {"path": relative(root, p), "type": "dir" if p.is_dir() else "file", "size": p.stat().st_size}
            )
            if len(entries) >= MAX_LIST:
                break
        return {
            "path": relative(root, base) or ".",
            "entries": entries,
            "truncated": len(entries) >= MAX_LIST,
        }

    def _walk(self, base: Path, recursive: bool) -> list[Path]:
        out: list[Path] = []
        stack = [base]
        while stack and len(out) < MAX_LIST:
            d = stack.pop()
            for p in sorted(d.iterdir()):
                if p.name in SKIP_DIRS or p.is_symlink():
                    continue
                out.append(p)
                if recursive and p.is_dir():
                    stack.append(p)
        return out

    async def _t_search(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        root = self.worktree(c.workspace_id)
        base = resolve(root, str(a.get("path", ".")), must_exist=True)
        pattern = str(a.get("pattern", ""))
        if not pattern:
            raise ToolFailure("pattern is required")
        try:
            rx = re.compile(pattern if a.get("regex") else re.escape(pattern))
        except re.error as exc:
            raise ToolFailure(f"invalid regex: {exc}") from exc
        limit = min(int(a.get("max_results", 100)), 500)
        matches: list[dict[str, Any]] = []
        for p in self._walk(base, True) if base.is_dir() else [base]:
            if not p.is_file() or p.stat().st_size > 1_000_000:
                continue
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    matches.append({"path": relative(root, p), "line": i, "text": line[:300]})
                    if len(matches) >= limit:
                        return {"matches": matches, "truncated": True}
        return {"matches": matches, "truncated": False}

    # ------------------------------------------------------------------ terminal

    async def _t_run_command(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        argv = [str(x) for x in a["argv"]]
        cwd = check_cwd(str(a.get("cwd", ".")))
        timeout = max(1, min(int(a.get("timeout_seconds", 300)), self.s.max_command_seconds))
        r = await self.sandbox.run(c.workspace_id, argv, cwd, timeout)
        limit = self.s.output_tail_bytes
        return {
            "exit_code": r.exit_code,
            "stdout": _tail(r.stdout, limit),
            "stderr": _tail(r.stderr, limit // 2),
            "truncated": r.truncated or len(r.stdout) > limit,
            "duration_ms": r.duration_ms,
            "timed_out": r.timed_out,
        }

    # ------------------------------------------------------------------ git / github

    async def _t_git_status(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        changes = await self.git.status(self.gitdir(c.workspace_id), self.worktree(c.workspace_id))
        return {"branch": c.branch, "changes": changes[:500], "clean": not changes}

    async def _t_git_diff(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        stat, patch, truncated = await self.git.diff(
            self.gitdir(c.workspace_id), self.worktree(c.workspace_id), self.s.max_read_bytes
        )
        return {"stat": stat, "patch": patch, "truncated": truncated}

    async def _t_git_commit(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        message = str(a.get("message", "")).strip()
        if not message or len(message) > 5000:
            raise ToolFailure("a commit message (1-5000 characters) is required")
        gitdir = self.gitdir(c.workspace_id)
        sha, files, created = await self.git.commit(gitdir, self.worktree(c.workspace_id), message)
        # `ahead`: commits beyond the base branch (None = unknown). 0 means the task changed nothing that is
        # not already on the base, so there is nothing to open a pull request for.
        ahead = await self.git.ahead(gitdir, c.base_branch)
        return {"sha": sha, "files": files, "created": created, "ahead": ahead}

    async def _t_push(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        sha = await self.git.push(self.gitdir(c.workspace_id), c.branch)
        return {"branch": c.branch, "sha": sha}

    async def _t_open_pull_request(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        title = str(a.get("title", "")).strip()[:250]
        if not title:
            raise ToolFailure("a title is required")
        body = str(a.get("body", ""))[:60_000]
        pr = await self.github.ensure_pull_request(c.repo, c.branch, c.base_branch, title, body)
        return {"number": pr.number, "url": pr.url, "head_sha": pr.head_sha, "created": pr.created}

    async def _t_get_checks(self, c: ToolTokenClaims, a: dict[str, Any]) -> dict[str, Any]:
        sha = await self.git.head(self.gitdir(c.workspace_id))
        return {"sha": sha, **(await self.github.checks(c.repo, sha))}


def _summary(result: dict[str, Any] | None) -> dict[str, Any]:
    """Small, content-free view of a result for the audit record."""
    if not result:
        return {}
    out: dict[str, Any] = {}
    for k, v in result.items():
        if k in ("content", "patch", "stdout", "stderr"):
            out[k + "_bytes"] = len(str(v))
        elif isinstance(v, list):
            out[k + "_count"] = len(v)
        else:
            out[k] = v
    return out
