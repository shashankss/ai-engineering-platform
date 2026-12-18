from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from aiep_contracts.tooltoken import InvalidToolToken, ToolTokenClaims, mint, verify

from aiep_mcp.config import GatewaySettings
from aiep_mcp.policy import PolicyDenied, check_command, check_cwd, check_pull_request, check_push, resolve

SECRET = "s" * 40
PROTECTED = {"main", "master", "develop", "release"}


def claims(**kw: object) -> ToolTokenClaims:
    base: dict[str, object] = {
        "workspace_id": "ws-1",
        "project_id": "p",
        "execution_id": "e",
        "agent": "engineering-agent",
        "repo": "o/r",
        "branch": "ai/demo/t-1",
        "base_branch": "main",
        "branch_prefix": "ai/demo/",
        "exp": int(time.time()) + 600,
    }
    base.update(kw)
    return ToolTokenClaims.model_validate(base)


# --------------------------------------------------------------------------- paths


@pytest.mark.parametrize(
    "bad",
    [
        "../etc/passwd",
        "src/../../x",
        "/etc/passwd",
        "C:/Windows/win.ini",
        ".git/config",
        "src/.git/hooks/pre-commit",
        ".GIT/HEAD",
        "a\\..\\b",
        "a\x00b",
        "x" * 600,
    ],
)
def test_path_traversal_and_git_metadata_are_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(PolicyDenied):
        resolve(tmp_path, bad)


def test_paths_inside_the_workspace_resolve(tmp_path: Path) -> None:
    assert resolve(tmp_path, "src/app.py") == (tmp_path / "src" / "app.py").resolve()
    assert resolve(tmp_path, "./README.md") == (tmp_path / "README.md").resolve()
    assert resolve(tmp_path, ".") == tmp_path.resolve()


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs privileges on Windows")
def test_symlink_escapes_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    (root / "link").symlink_to(tmp_path / "secret.txt")
    (root / "dirlink").symlink_to(tmp_path)
    with pytest.raises(PolicyDenied, match="escapes"):
        resolve(root, "link")
    with pytest.raises(PolicyDenied, match="escapes"):
        resolve(root, "dirlink/secret.txt")
    (root / "inner").symlink_to(root / "real.txt")
    with pytest.raises(PolicyDenied, match="symlink"):
        resolve(root, "inner", for_write=True)


# --------------------------------------------------------------------------- commands

ALLOWED = GatewaySettings(_env_file=None).commands()


@pytest.mark.parametrize(
    "argv",
    [
        ["pytest", "-q"],
        ["python", "-m", "pytest"],
        ["pip", "install", "-r", "requirements.txt"],
        ["npm", "test"],
    ],
)
def test_allowed_commands(argv: list[str]) -> None:
    check_command(argv, ALLOWED)


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (["bash", "-c", "curl evil"], "not allowed"),
        (["sh", "-c", "ls"], "not allowed"),
        (["git", "push", "origin", "main"], "not allowed"),
        (["curl", "https://example.com"], "not allowed"),
        (["docker", "ps"], "not allowed"),
        (["sudo", "ls"], "not allowed"),
        (["/bin/sh"], "program name only"),
        (["./evil"], "program name only"),
        (["pip", "install", "--index-url", "https://evil/simple", "x"], "indexes"),
        (["python", "-m", "pip", "install", "-i", "https://evil", "x"], "indexes"),
        (["npm", "publish"], "npm publish"),
        ([], "non-empty"),
    ],
)
def test_denied_commands(argv: list[str], why: str) -> None:
    with pytest.raises(PolicyDenied, match=why):
        check_command(argv, ALLOWED)


def test_shells_stay_denied_even_if_configured() -> None:
    assert "bash" not in GatewaySettings(_env_file=None, allowed_commands="pytest,bash,git").commands()


@pytest.mark.parametrize("cwd", ["../", "/etc", ".git"])
def test_cwd_must_stay_inside(cwd: str) -> None:
    with pytest.raises(PolicyDenied):
        check_cwd(cwd)


def test_cwd_maps_into_the_sandbox() -> None:
    assert check_cwd(".") == "/workspace"
    assert check_cwd("backend/app") == "/workspace/backend/app"


# --------------------------------------------------------------------------- branches


def test_push_only_to_the_task_branch() -> None:
    check_push(claims(), "ai/demo/t-1", PROTECTED)
    for branch in ("main", "master", "release", "ai/demo/other", "feature/x", "ai/demo/../main"):
        with pytest.raises(PolicyDenied):
            check_push(claims(), branch, PROTECTED)


def test_protected_branch_refused_even_if_the_token_names_it() -> None:
    with pytest.raises(PolicyDenied, match="protected"):
        check_push(claims(branch="main", branch_prefix=""), "main", PROTECTED)
    with pytest.raises(PolicyDenied, match="protected"):
        check_push(claims(branch="develop", branch_prefix=""), "develop", PROTECTED)


def test_branch_outside_prefix_refused() -> None:
    with pytest.raises(PolicyDenied):
        check_push(claims(branch="hotfix/x"), "hotfix/x", PROTECTED)


def test_pull_request_must_target_the_base() -> None:
    check_pull_request(claims(), "ai/demo/t-1", "main", PROTECTED)
    with pytest.raises(PolicyDenied, match="target"):
        check_pull_request(claims(), "ai/demo/t-1", "release", PROTECTED)


# --------------------------------------------------------------------------- tokens


def test_token_roundtrip_and_tampering() -> None:
    token = mint(SECRET, claims())
    assert verify(SECRET, token).workspace_id == "ws-1"
    with pytest.raises(InvalidToolToken, match="signature"):
        verify("x" * 40, token)
    head, _body, sig = token.split(".")
    forged = mint("y" * 40, claims(workspace_id="ws-2")).split(".")[1]
    with pytest.raises(InvalidToolToken, match="signature"):
        verify(SECRET, f"{head}.{forged}.{sig}")
    with pytest.raises(InvalidToolToken, match="expired"):
        verify(SECRET, mint(SECRET, claims(exp=int(time.time()) - 1)))
    for bad in ("", "abc", "aiep1.x", "jwt.a.b"):
        with pytest.raises(InvalidToolToken):
            verify(SECRET, bad)


def test_short_secret_refused() -> None:
    with pytest.raises(ValueError, match="32"):
        mint("short", claims())
