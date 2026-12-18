"""Tool policy gate: pure checks run before any tool touches a workspace, the sandbox or GitHub.

The sandbox container is the real isolation boundary for code execution; this gate is defence in depth and
keeps the agent inside its task: its own workspace directory, its own branch, an allow-listed set of commands,
and no access to git metadata.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path, PurePosixPath

from aiep_contracts.tooltoken import ToolTokenClaims

MAX_PATH = 500
_BAD_CHARS = re.compile(r"[\x00-\x1f\\]")
BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")


class PolicyDenied(Exception):
    """The call is refused. The message is safe to show to the agent and to record."""


def _clean_relative(rel: str) -> PurePosixPath:
    if not isinstance(rel, str) or len(rel) > MAX_PATH:
        raise PolicyDenied("invalid path")
    if _BAD_CHARS.search(rel):
        raise PolicyDenied("path contains control characters or backslashes")
    rel = rel.strip() or "."
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise PolicyDenied("absolute paths are not allowed; use a path relative to the repository root")
    parts = PurePosixPath(rel).parts
    if ".." in parts:
        raise PolicyDenied("'..' is not allowed in paths")
    if any(p.lower() == ".git" for p in parts):
        raise PolicyDenied("git metadata is not accessible; use the git tools")
    return PurePosixPath(posixpath.normpath(rel))


def resolve(root: Path, rel: str, *, must_exist: bool = False, for_write: bool = False) -> Path:
    """Map a repository-relative path into `root`, refusing anything that escapes it (incl. via symlinks)."""
    clean = _clean_relative(rel)
    base = root.resolve()
    target = base.joinpath(*clean.parts)
    if for_write and target.is_symlink():
        raise PolicyDenied("writing through a symlink is not allowed")
    resolved = target.resolve()
    if not resolved.is_relative_to(base):
        raise PolicyDenied("path escapes the workspace")
    if for_write and resolved.parent != base and not resolved.parent.resolve().is_relative_to(base):
        raise PolicyDenied("path escapes the workspace")
    if must_exist and not resolved.exists():
        raise PolicyDenied(f"{rel} does not exist")
    return resolved


def relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def check_command(argv: list[str], allowed: set[str]) -> None:
    if not argv or not all(isinstance(a, str) for a in argv):
        raise PolicyDenied("argv must be a non-empty list of strings")
    if any("\x00" in a for a in argv) or sum(len(a) for a in argv) > 20_000:
        raise PolicyDenied("argv is too long or contains NUL")
    program = argv[0]
    if "/" in program or "\\" in program:
        raise PolicyDenied("give the program name only (it is looked up on PATH inside the sandbox)")
    if program not in allowed:
        raise PolicyDenied(f"command '{program}' is not allowed")
    if program in ("pip", "pip3") or argv[:3] in (["python", "-m", "pip"], ["python3", "-m", "pip"]):
        _check_pip(argv)
    if program == "npm" and len(argv) > 1 and argv[1] in ("publish", "login", "adduser", "token"):
        raise PolicyDenied(f"npm {argv[1]} is not allowed")


def _check_pip(argv: list[str]) -> None:
    args = argv[3:] if argv[0].startswith("python") else argv[1:]
    for a in args:
        if a.startswith(("--index-url", "--extra-index-url", "-i", "--trusted-host")):
            raise PolicyDenied("custom package indexes are not allowed")


def check_cwd(rel: str) -> str:
    """Repository-relative working directory -> path inside the sandbox."""
    clean = _clean_relative(rel or ".")
    return "/workspace/" + clean.as_posix() if clean.parts else "/workspace"


def check_push(claims: ToolTokenClaims, branch: str, protected: set[str]) -> None:
    if not BRANCH.match(branch) or ".." in branch or branch.endswith((".lock", "/")):
        raise PolicyDenied("invalid branch name")
    if branch in protected or branch == claims.base_branch:
        raise PolicyDenied(f"pushing to '{branch}' is not allowed (protected branch)")
    if branch != claims.branch or not branch.startswith(claims.branch_prefix):
        raise PolicyDenied(f"this workspace may only push to '{claims.branch}'")


def check_pull_request(claims: ToolTokenClaims, head: str, base: str, protected: set[str]) -> None:
    check_push(claims, head, protected)
    if base != claims.base_branch:
        raise PolicyDenied(f"pull requests must target '{claims.base_branch}'")
