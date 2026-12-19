from __future__ import annotations

from pathlib import Path

import pytest

from aiep_mcp.policy import PolicyDenied
from aiep_mcp.tools import ToolFailure, ToolService
from tests.conftest import REPO, BrokenAudit, Env, git


async def prepared(env: Env) -> Path:
    out = await env.service.prepare("ws-1", REPO, "main", "ai/demo/t-1")
    assert out["branch"] == "ai/demo/t-1"
    return env.service.worktree("ws-1")


async def test_prepare_checks_out_the_task_branch_outside_the_sandbox_view(env: Env) -> None:
    wt = await prepared(env)
    assert (wt / "app.py").exists()
    assert not (wt / ".git").exists()  # git metadata lives in /gitdirs, invisible to the sandbox
    assert (env.service.gitdir("ws-1") / "HEAD").exists()
    assert env.sandbox.ensured == ["ws-1"]


async def test_prepare_is_idempotent_and_keeps_work(env: Env) -> None:
    wt = await prepared(env)
    (wt / "new.py").write_text("x = 1\n")
    await prepared(env)
    assert (wt / "new.py").read_text() == "x = 1\n"


async def test_fs_tools(env: Env) -> None:
    await prepared(env)
    c = env.claims()
    w = await env.service.call(
        c, "write_file", {"path": "src/calc.py", "content": "def mul(a, b):\n    return a * b\n"}
    )
    assert w == {"path": "src/calc.py", "bytes": 32, "created": True}
    r = await env.service.call(c, "read_file", {"path": "src/calc.py"})
    assert r["content"].startswith("def mul")
    listing = await env.service.call(c, "list_dir", {"path": ".", "recursive": True})
    assert {e["path"] for e in listing["entries"]} >= {"README.md", "app.py", "src", "src/calc.py"}
    found = await env.service.call(c, "search", {"pattern": "return a"})
    assert {m["path"] for m in found["matches"]} == {"app.py", "src/calc.py"}
    assert (await env.service.call(c, "delete_file", {"path": "src/calc.py"}))["deleted"] is True


async def test_every_call_is_audited_with_redacted_args(env: Env) -> None:
    await prepared(env)
    await env.service.call(env.claims(), "write_file", {"path": "a.py", "content": "secret-ish content"})
    (rec,) = env.audit.records.values()
    assert rec["decision"] == "allowed"
    assert rec["server"] == "fs"
    assert rec["execution_id"] == "e-1"
    assert rec["workspace_id"] == "ws-1"
    assert rec["args_redacted"]["content"]["bytes"] == 18  # size + hash, never the content
    assert "secret-ish" not in str(rec)
    assert rec["exit_code"] == 0
    assert rec["duration_ms"] >= 0


async def test_denied_calls_are_recorded_and_not_run(env: Env) -> None:
    await prepared(env)
    c = env.claims()
    with pytest.raises(PolicyDenied):
        await env.service.call(c, "write_file", {"path": ".git/hooks/pre-commit", "content": "evil"})
    with pytest.raises(PolicyDenied):
        await env.service.call(c, "read_file", {"path": "../../etc/passwd"})
    with pytest.raises(PolicyDenied):
        await env.service.call(c, "run_command", {"argv": ["curl", "https://evil"]})
    assert env.sandbox.calls == []
    decisions = [(r["tool"], r["decision"]) for r in env.audit.records.values()]
    assert decisions == [("write_file", "denied"), ("read_file", "denied"), ("run_command", "denied")]
    assert all(r["reason"] for r in env.audit.records.values())


async def test_no_audit_no_call(env: Env) -> None:
    await prepared(env)
    svc = ToolService(env.settings, env.service.git, env.github, env.sandbox, BrokenAudit())
    with pytest.raises(ToolFailure, match="audit"):
        await svc.call(env.claims(), "run_command", {"argv": ["pytest"]})
    assert env.sandbox.calls == []


async def test_run_command_goes_to_the_sandbox(env: Env) -> None:
    await prepared(env)
    env.sandbox.exit_code = 1
    r = await env.service.call(
        env.claims(), "run_command", {"argv": ["pytest", "-q"], "cwd": "tests", "timeout_seconds": 99999}
    )
    assert r["exit_code"] == 1
    assert env.sandbox.calls == [
        ("ws-1", ["pytest", "-q"], "/workspace/tests", env.settings.max_command_seconds)
    ]
    (rec,) = env.audit.records.values()
    assert rec["exit_code"] == 1


async def test_commit_push_and_pull_request(env: Env) -> None:
    wt = await prepared(env)
    c = env.claims()
    (wt / "feature.py").write_text("VALUE = 42\n")
    status = await env.service.call(c, "git_status", {})
    assert status["changes"] == ["?? feature.py"]
    diff = await env.service.call(c, "git_diff", {})
    assert "VALUE = 42" in diff["patch"]
    commit = await env.service.call(c, "git_commit", {"message": "feat: add feature"})
    assert commit["created"] is True
    assert commit["files"] == ["feature.py"]
    assert commit["ahead"] == 1  # one commit beyond main: there is something to open a PR for
    pushed = await env.service.call(c, "push", {})
    assert git("rev-parse", "refs/heads/ai/demo/t-1", cwd=env.remote) == pushed["sha"] == commit["sha"]
    assert git("rev-parse", "refs/heads/main", cwd=env.remote) != pushed["sha"]  # main untouched
    pr = await env.service.call(c, "open_pull_request", {"title": "T-1: feature", "body": "Implements T-1"})
    assert (pr["number"], pr["created"], pr["head_sha"]) == (1, True, pushed["sha"])
    again = await env.service.call(c, "open_pull_request", {"title": "T-1: feature"})
    assert (again["number"], again["created"]) == (1, False)  # idempotent retry
    author = git("log", "-1", "--format=%an <%ae>", "refs/heads/ai/demo/t-1", cwd=env.remote)
    assert author == "AIEP Engineering Agent <aiep-agent@users.noreply.github.com>"


async def test_nothing_to_commit(env: Env) -> None:
    await prepared(env)
    out = await env.service.call(env.claims(), "git_commit", {"message": "noop"})
    assert out["created"] is False
    assert out["files"] == []
    assert out["ahead"] == 0  # the branch is the base: no pull request is possible


async def test_ahead_sees_a_base_that_moved_and_unknown_is_none(env: Env) -> None:
    """The task's work landed on main through another change: the branch is behind, not ahead."""
    wt = await prepared(env)
    c = env.claims()
    (wt / "a.py").write_text("A = 1\n")
    first = await env.service.call(c, "git_commit", {"message": "a"})
    assert first["ahead"] == 1
    # the same commit reaches main (e.g. merged from another task's PR)
    await env.service.call(c, "push", {})
    git("update-ref", "refs/heads/main", first["sha"], cwd=env.remote)
    again = await env.service.call(c, "git_commit", {"message": "nothing new"})
    assert (again["created"], again["ahead"]) == (False, 0)
    # a base that cannot be fetched is unknown, never "0 commits ahead"
    assert await env.service.git.ahead(env.service.gitdir(c.workspace_id), "no-such-branch") is None


async def test_push_to_protected_branch_is_refused(env: Env) -> None:
    await prepared(env)
    with pytest.raises(PolicyDenied, match="protected"):
        await env.service.call(env.claims(branch="main", branch_prefix=""), "push", {})
    with pytest.raises(PolicyDenied):  # a token for a branch outside the project's prefix
        await env.service.call(env.claims(branch="feature/x"), "open_pull_request", {"title": "x"})


async def test_retry_continues_from_the_pushed_branch(env: Env) -> None:
    wt = await prepared(env)
    c = env.claims()
    (wt / "step1.py").write_text("A = 1\n")
    await env.service.call(c, "git_commit", {"message": "step 1"})
    await env.service.call(c, "push", {})
    await env.service.destroy("ws-1")  # the workspace is lost (TTL, crash)
    assert env.sandbox.destroyed == ["ws-1"]
    wt = await prepared(env)
    assert (wt / "step1.py").read_text() == "A = 1\n"  # continued from the remote branch, not from main


async def test_hooks_planted_in_the_worktree_never_run(env: Env) -> None:
    wt = await prepared(env)
    # Code in the sandbox can write anywhere in the work tree, e.g. fake git metadata; the gateway's git uses
    # its own git dir, so none of it is read.
    (wt / ".git").mkdir()
    (wt / ".git" / "hooks").mkdir()
    marker = wt.parent / "pwned"
    (wt / ".git" / "hooks" / "pre-commit").write_text(f"#!/bin/sh\ntouch {marker.as_posix()}\n")
    (wt / ".git" / "config").write_text("[core]\n\thooksPath = .git/hooks\n")
    (wt / "x.py").write_text("x = 1\n")
    await env.service.call(env.claims(), "git_commit", {"message": "x"})
    assert not marker.exists()
    files = git("show", "--name-only", "--format=", "HEAD", cwd=env.service.gitdir("ws-1"))
    assert files == "x.py"  # git never treats a work-tree .git directory as content
    assert not any(
        p.startswith(".git/") for p in (await env.service.call(env.claims(), "git_status", {}))["changes"]
    )


async def test_unknown_workspace_ids_refused(env: Env) -> None:
    with pytest.raises(PolicyDenied):
        await env.service.prepare("../x", REPO, "main", "ai/demo/t-1")
