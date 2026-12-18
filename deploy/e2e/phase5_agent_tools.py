#!/usr/bin/env python
# Usage (repo root, stack up, scripted engineering agent running: see stub_agents.py):
#   python deploy/e2e/phase5_agent_tools.py .env
"""Live check of the Engineering Agent's development skills over the real tool chain, without GitHub writes:

worker -> A2A message/send (code.implement, then tests.write) -> Engineering Agent (scripted LLM, real MCP
client) -> MCP gateway (policy, audit) -> sandbox. The workspace is a clone of a public repo, so nothing is
pushed. Runs inside the worker container (it holds the A2A token and the tool-token secret).
"""

import json
import os
import re
import subprocess
import sys

COMPOSE = ["docker", "compose", "-f", "deploy/docker-compose.yml"]


def inner() -> None:
    import asyncio
    import secrets
    import time
    import uuid

    import httpx
    from aiep_contracts.development import SKILL_IMPLEMENT, SKILL_TESTS, DevInput, TaskBrief, ToolAccess
    from aiep_contracts.skills import SkillRequest
    from aiep_contracts.tooltoken import ToolTokenClaims, mint

    from app.core.config import get_settings
    from app.integrations.a2a.http import A2AHttpClient
    from app.services.executions import parse_task

    s = get_settings()
    ex_id, project_id = os.environ["EXEC_ID"], os.environ["PROJECT_ID"]
    ws, branch = f"e2e-agent-{secrets.token_hex(3)}", "ai/e2e/agent-tools"
    out: dict = {"workspace": ws}

    async def main() -> None:
        admin = {"Authorization": f"Bearer {s.mcp_admin_token.get_secret_value()}"}
        a2a = A2AHttpClient(s.agent_a2a_token.get_secret_value(), timeout=600)
        async with httpx.AsyncClient(base_url=s.mcp_admin_url, headers=admin, timeout=300) as h:
            (await h.post("/admin/workspaces", json={"workspace_id": ws, "repo": "octocat/Hello-World", "base_branch": "master", "branch": branch})).raise_for_status()
            try:
                claims = ToolTokenClaims(
                    workspace_id=ws, project_id=project_id, execution_id=ex_id, agent="engineering-agent",
                    repo="octocat/Hello-World", branch=branch, base_branch="master", branch_prefix="ai/e2e/",
                    exp=int(time.time()) + 900,
                )
                access = ToolAccess(
                    mcp_url=s.mcp_public_url, token=mint(s.mcp_token_secret.get_secret_value(), claims),
                    workspace_id=ws, repo="octocat/Hello-World", branch=branch, base_branch="master",
                )
                task = TaskBrief(task_id=str(uuid.uuid4()), ref="T-9.9.9", title="Add an adder", description="Add add(a, b).")
                for skill, extra in ((SKILL_IMPLEMENT, {}), (SKILL_TESTS, {"implementation_summary": "Added add(a, b)."})):
                    inputs = DevInput(task=task, tools=access, max_steps=10, **extra).model_dump(mode="json")
                    req = SkillRequest(skill=skill, project_id=uuid.UUID(project_id), execution_id=uuid.UUID(ex_id), inputs=inputs)
                    t = await a2a.send("http://engineering-agent:8080/a2a", req, message_id=str(uuid.uuid4()), blocking=True)
                    result, failure = parse_task(t, skill)
                    out[skill] = {"state": t.status.state.value, "output": result.output if result else None,
                                  "failure": failure.model_dump() if failure else None,
                                  "token_echoed": access.token in json.dumps(t.wire())}
            finally:
                await h.delete(f"/admin/workspaces/{ws}")
                await a2a.aclose()

    asyncio.run(main())
    print("RESULT " + json.dumps(out, default=str))


def outer(env_file: str) -> None:
    import httpx

    env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(env_file, encoding="utf-8").read(), re.M))
    api = "http://localhost:8080/api/v1"
    with httpx.Client(timeout=30) as c:
        tok = c.post(f"{api}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        ex = next(e for e in c.get(f"{api}/executions", headers=h).json() if e["agent_name"] == "engineering-agent")
        before = len(c.get(f"{api}/executions/{ex['id']}", headers=h).json()["tool_invocations"])
        src = open(__file__, encoding="utf-8").read()
        proc = subprocess.run(
            [*COMPOSE, "--env-file", env_file, "exec", "-T", "-e", f"EXEC_ID={ex['id']}", "-e", f"PROJECT_ID={ex['project_id']}",
             "worker", "python", "-", "--inner"],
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

        impl, tests = r["code.implement"], r["tests.write"]
        print(f"1. code.implement over A2A, workspace {r['workspace']}")
        check(impl["state"] == "completed", f"task {impl['state']} {impl['failure'] or ''}")
        out = impl["output"] or {}
        check(len(out.get("files_changed", [])) == 1 and out["files_changed"][0].endswith(".py"), f"files changed: {out.get('files_changed')}")
        check(out.get("stopped_reason") == "done", f"{out.get('steps')} steps, stopped: {out.get('stopped_reason')}")
        print("2. tests.write over A2A")
        check(tests["state"] == "completed", f"task {tests['state']} {tests['failure'] or ''}")
        t_out = tests["output"] or {}
        check(t_out.get("tests_passed") is True, "tests passed in the sandbox: " + " / ".join(f"{' '.join(cmd['command'][:3])} -> {cmd['exit_code']}" for cmd in t_out.get("commands", [])))
        check(not impl["token_echoed"] and not tests["token_echoed"], "the tool token is not echoed in the A2A result")
        print("3. platform audit")
        new = c.get(f"{api}/executions/{ex['id']}", headers=h).json()["tool_invocations"][before:]
        check(len(new) >= 6, f"{len(new)} tool calls recorded: {[t['tool'] for t in new]}")
        check(all(t["decision"] == "allowed" and t["exit_code"] == 0 for t in new), "all allowed, all exit 0")
        print("PHASE 5 AGENT TOOLS OK" if ok else "PHASE 5 AGENT TOOLS FAILED")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if "--inner" in sys.argv:
        inner()
    else:
        outer(sys.argv[1])
