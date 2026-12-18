#!/usr/bin/env python
# Usage (repo root, stack up): python deploy/e2e/phase5_tools.py .env
"""Live MCP tool chain without GitHub credentials: a real MCP client (official SDK, streamable HTTP) with a
worker-minted per-execution token -> MCP gateway policy gate -> platform tool audit (PostgreSQL) -> sandbox.

The workspace is a clone of a public repo (octocat/Hello-World), so nothing is pushed. The script re-runs
itself inside the mcp-gateway container (the tools network is internal) and then checks, through the platform
API, that every call was recorded against the agent execution, denials included.
"""

import json
import os
import re
import subprocess
import sys
import time

COMPOSE = ["docker", "compose", "-f", "deploy/docker-compose.yml"]


def inner() -> None:
    import asyncio
    import secrets

    import httpx
    import httpx2
    from aiep_contracts.tooltoken import ToolTokenClaims, mint
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    ex_id, project_id = os.environ["EXEC_ID"], os.environ["PROJECT_ID"]
    ws = f"e2e-tools-{secrets.token_hex(3)}"
    branch = "ai/e2e/tools-check"
    out: dict = {"workspace": ws, "calls": []}

    async def main() -> None:
        admin = {"Authorization": f"Bearer {os.environ['MCP_ADMIN_TOKEN']}"}
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8080", headers=admin, timeout=300) as h:
            r = await h.post(
                "/admin/workspaces",
                json={"workspace_id": ws, "repo": "octocat/Hello-World", "base_branch": "master", "branch": branch},
            )
            r.raise_for_status()
            out["prepared"] = r.json()
            claims = ToolTokenClaims(
                workspace_id=ws,
                project_id=project_id,
                execution_id=ex_id,
                agent="engineering-agent",
                repo="octocat/Hello-World",
                branch=branch,
                base_branch="master",
                branch_prefix="ai/e2e/",
                exp=int(time.time()) + 600,
            )
            token = mint(os.environ["MCP_TOKEN_SECRET"], claims)
            http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=600)
            try:
                async with http, Client(streamable_http_client("http://127.0.0.1:8080/mcp", http_client=http)) as c:
                    out["tools"] = sorted(t.name for t in (await c.list_tools()).tools)

                    async def call(name: str, args: dict) -> dict:
                        res = await c.call_tool(name, args)
                        item = {"tool": name, "error": res.is_error}
                        if res.is_error:
                            item["message"] = " ".join(getattr(x, "text", "") for x in res.content)[:200]
                        else:
                            item["data"] = res.structured_content
                        out["calls"].append(item)
                        return item

                    await call("write_file", {"path": "calc.py", "content": "def add(a, b):\n    return a + b\n"})
                    await call(
                        "write_file",
                        {"path": "tests/test_calc.py", "content": "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"},
                    )
                    await call("run_command", {"argv": ["pip", "install", "--user", "--quiet", "pytest"], "timeout_seconds": 300})
                    await call("run_command", {"argv": ["python", "-m", "pytest", "-q"], "timeout_seconds": 120})
                    await call("read_file", {"path": "../../etc/passwd"})
                    await call("run_command", {"argv": ["curl", "https://example.com"]})
                    await call("write_file", {"path": ".git/hooks/pre-commit", "content": "evil"})
                    await call("git_status", {})
                    await call("git_commit", {"message": "e2e: add calc with a test"})
            finally:
                await h.delete(f"/admin/workspaces/{ws}")

    asyncio.run(main())
    print("RESULT " + json.dumps(out, default=str))


def outer(env_file: str) -> None:
    import httpx

    env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(env_file, encoding="utf-8").read(), re.M))
    api = "http://127.0.0.1:8080/api/v1"
    with httpx.Client(timeout=30) as c:
        tok = c.post(
            f"{api}/auth/login",
            json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]},
        ).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        execs = [e for e in c.get(f"{api}/executions", headers=h).json() if e["agent_name"] == "engineering-agent"]
        assert execs, "needs one engineering-agent execution (run phase4_architecture.py once)"
        ex = execs[0]
        before = len(c.get(f"{api}/executions/{ex['id']}", headers=h).json()["tool_invocations"])
        print(f"1. agent execution {ex['id']} ({ex['skill']}), {before} tool calls recorded so far")
        src = open(__file__, encoding="utf-8").read()
        proc = subprocess.run(
            [*COMPOSE, "--env-file", env_file, "exec", "-T", "-e", f"EXEC_ID={ex['id']}", "-e", f"PROJECT_ID={ex['project_id']}",
             "mcp-gateway", "python", "-", "--inner"],
            input=src, capture_output=True, text=True, encoding="utf-8",
        )
        line = next((x for x in proc.stdout.splitlines() if x.startswith("RESULT ")), None)
        if line is None:
            raise SystemExit(f"FAIL inner run:\n{proc.stdout[-2000:]}\n{proc.stderr[-3000:]}")
        r = json.loads(line[7:])
        ok = True

        def check(cond: bool, what: str) -> None:
            nonlocal ok
            print(f"  {'ok ' if cond else 'FAIL'} {what}")
            ok = ok and cond

        print(f"2. MCP session to the gateway, workspace {r['workspace']} at {r['prepared']['head_sha'][:8]}")
        check("open_pull_request" in r["tools"] and not any("merge" in t for t in r["tools"]), f"{len(r['tools'])} tools listed, no merge tool")
        calls = r["calls"]
        check(not calls[0]["error"] and not calls[1]["error"], "write_file x2")
        check(not calls[2]["error"] and calls[2]["data"]["exit_code"] == 0, "pip install pytest in the sandbox (through the egress proxy)")
        check(not calls[3]["error"] and calls[3]["data"]["exit_code"] == 0 and "1 passed" in calls[3]["data"]["stdout"], "pytest passes in the sandbox: " + (calls[3].get("data") or {}).get("stdout", "").strip()[-40:])
        check(calls[4]["error"] and "denied by policy" in calls[4]["message"], "read ../../etc/passwd denied")
        check(calls[5]["error"] and "not allowed" in calls[5]["message"], "curl denied")
        check(calls[6]["error"] and "git metadata" in calls[6]["message"], "write .git/hooks denied")
        check(not calls[7]["error"] and sorted(calls[7]["data"]["changes"]) == ["?? calc.py", "?? tests/test_calc.py"], "git_status sees exactly the two new files")
        check(not calls[8]["error"] and calls[8]["data"]["created"], "git_commit (local; nothing pushed)")

        print("3. platform audit (PostgreSQL) for that execution")
        detail = c.get(f"{api}/executions/{ex['id']}", headers=h).json()
        new = detail["tool_invocations"][before:]
        check(len(new) == len(calls), f"{len(new)} new tool_invocations for {len(calls)} calls")
        decisions = [(t["tool"], t["decision"]) for t in new]
        check(decisions[4:7] == [("read_file", "denied"), ("run_command", "denied"), ("write_file", "denied")], "denials recorded as denied, with reasons")
        check(all(t["reason"] for t in new[4:7]), "every denial has a reason")
        check(all(t["exit_code"] is not None for t in new if t["decision"] == "allowed"), "allowed calls completed with an exit code")
        check("evil" not in json.dumps(new) and "return a + b" not in json.dumps(new), "file contents not stored (size + hash only)")
        print("PHASE 5 TOOLS OK" if ok else "PHASE 5 TOOLS FAILED")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if "--inner" in sys.argv:
        inner()
    else:
        outer(sys.argv[1])
