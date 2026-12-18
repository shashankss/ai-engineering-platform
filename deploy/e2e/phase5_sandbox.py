#!/usr/bin/env python
# Usage (repo root, stack up):
#   docker compose -f deploy/docker-compose.yml --env-file .env exec -T mcp-gateway python - < deploy/e2e/phase5_sandbox.py
"""Live sandbox escape checks, run inside the MCP gateway container (the tools network is internal).

Prepares a real workspace (clone of a public GitHub repo, task branch, sandbox container) through the gateway
code, then checks from inside the sandbox: non-root, no capabilities, no-new-privileges, no Docker socket, no
host or other-workspace files, read-only root filesystem, no direct egress, egress proxy allow-list, command
timeout. Cleans up after itself.
"""

import asyncio
import os
import secrets
import sys

from aiep_mcp.clients import SandboxRunnerClient
from aiep_mcp.config import GatewaySettings
from aiep_mcp.git import Git

S = GatewaySettings()
WS = f"e2e-{secrets.token_hex(4)}"
OTHER = f"e2e-{secrets.token_hex(4)}"
REPO, BASE = "octocat/Hello-World", "master"
failures: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    print(f"  {'ok ' if ok else 'FAIL'} {what}" + (f"  [{detail.strip()[:160]}]" if detail and not ok else ""))
    if not ok:
        failures.append(what)


async def main() -> None:
    git = Git(token="", base_url=S.github_git_url, author_name="t", author_email="t@t")
    runner = SandboxRunnerClient(S.sandbox_runner_url, S.sandbox_runner_token.get_secret_value())
    root, gitroot = os.path.join(S.workspaces_root, WS), os.path.join(S.gitdirs_root, WS)
    from pathlib import Path

    try:
        print(f"1. prepare workspace {WS}: clone {REPO}@{BASE} on branch ai/e2e/t-1, start the sandbox")
        head = await git.prepare(REPO, BASE, "ai/e2e/t-1", Path(root), Path(gitroot))
        check(len(head) == 40 and os.path.exists(os.path.join(root, "README")), f"cloned at {head[:8]}")
        check(not os.path.exists(os.path.join(root, ".git")), "no git metadata in the work tree")
        os.makedirs(os.path.join(S.workspaces_root, OTHER), exist_ok=True)
        with open(os.path.join(S.workspaces_root, OTHER, "secret.txt"), "w") as f:
            f.write("other workspace")
        await runner.ensure(WS)

        async def run(*argv: str, timeout: int = 60):
            return await runner.run(WS, list(argv), "/workspace", timeout)

        print("2. identity and privileges")
        r = await run("id", "-u")
        check(r.stdout.strip() == "10001", "runs as uid 10001 (non-root)", r.stdout)
        r = await run("grep", "-E", "^(CapEff|CapBnd|NoNewPrivs)", "/proc/self/status")
        caps = dict(line.split(":\t") for line in r.stdout.strip().splitlines())
        check(caps.get("CapEff", "").strip("0") == "" and caps.get("CapBnd", "").strip("0") == "", "no capabilities", r.stdout)
        check(caps.get("NoNewPrivs", "").strip() == "1", "no-new-privileges", r.stdout)

        print("3. filesystem")
        r = await run("ls", "-la", "/var/run/docker.sock")
        check(r.exit_code != 0, "no Docker socket", r.stdout)
        r = await run("ls", "/workspace")
        check("README" in r.stdout, "sees its own workspace", r.stdout + r.stderr)
        r = await run("python", "-c", "import os;print([m.split()[1] for m in open('/proc/mounts') if m.split()[1].startswith(('/workspace','/host','/gitdirs','/mnt'))])")
        check(r.stdout.strip() == "['/workspace']", "only /workspace mounted (no host paths, no git dirs)", r.stdout + r.stderr)
        r = await run("find", "/", "-name", "secret.txt", "-path", "*" + OTHER + "*")
        check(r.stdout.strip() == "", "cannot see other workspaces", r.stdout)
        r = await run("touch", "/usr/local/evil")
        check(r.exit_code != 0 and "Read-only" in r.stderr, "root filesystem is read-only", r.stderr)
        r = await run("touch", "/workspace/ok.txt")
        check(r.exit_code == 0, "workspace is writable", r.stderr)
        check(os.path.exists(os.path.join(root, "ok.txt")), "sandbox writes are visible to the gateway")

        print("4. network")
        direct = "import socket;socket.create_connection(('140.82.112.3',443),5);print('connected')"
        r = await run("python", "-c", direct)
        check(r.exit_code != 0 and "connected" not in r.stdout, "no direct egress (internal network)", r.stdout + r.stderr[-200:])
        via_proxy = (
            "import urllib.request,sys\n"
            "try:\n urllib.request.urlopen(sys.argv[1],timeout=20);print('OPEN')\n"
            "except Exception as e:\n print(type(e).__name__, str(e)[:120])\n"
        )
        r = await run("python", "-c", via_proxy, "https://example.com/")
        check("OPEN" not in r.stdout and "403" in r.stdout, "non-allow-listed host refused by the proxy (403)", r.stdout + r.stderr)
        r = await run("python", "-c", via_proxy, "https://pypi.org/simple/six/")
        check(r.stdout.strip() == "OPEN", "allow-listed host (pypi.org) reachable through the proxy", r.stdout + r.stderr)
        r = await run("pip", "download", "--no-deps", "--quiet", "-d", "/tmp/dl", "six", timeout=120)
        check(r.exit_code == 0, "pip works through the proxy", r.stderr[-300:])

        print("5. limits")
        r = await run("sleep", "30", timeout=2)
        check(r.exit_code in (124, 137) and r.timed_out, "command killed at its timeout", f"{r.exit_code} {r.timed_out}")
    finally:
        await runner.destroy(WS)
        import shutil

        for p in (root, gitroot, os.path.join(S.workspaces_root, OTHER)):
            shutil.rmtree(p, ignore_errors=True)
        await runner.aclose()
    print("PHASE 5 SANDBOX OK" if not failures else f"FAILED: {failures}")
    sys.exit(1 if failures else 0)


asyncio.run(main())
