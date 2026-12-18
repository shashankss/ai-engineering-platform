#!/usr/bin/env python
# Usage (repo root, stack up, GITHUB_TOKEN set, stub agents running: see stub_agents.py):
#   python deploy/e2e/phase5_development.py .env
"""Phase 5 exit criterion, live: one OpenProject task becomes a real PR with passing CI on the test repo, and
every tool call is audited.

SRS and architecture approvals are given by this script (as a person would in the UI). The PR is left open
on purpose: agents cannot merge, a person reviews it.
"""

import re
import sys
import time

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://localhost:8080/api/v1"
GH = "https://api.github.com"
if not env.get("GITHUB_TOKEN"):
    raise SystemExit("GITHUB_TOKEN is not set in .env (fine-grained PAT for the test repo); see .env.example")
REPO = env.get("GITHUB_DEFAULT_REPO") or "shashankss/aiep-sandbox"
REQUIREMENT = (
    "Build a tiny Python utility library for a calculator app. It needs an add function for two integers, "
    "with unit tests. Keep it to the standard library."
)


def wait(fn, what, timeout=1800, every=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            print(f"  ok  {what} ({time.time() - t0:.0f}s)")
            return v
        time.sleep(every)
    raise SystemExit(f"  FAIL {what} (timeout {timeout}s)")


gh = httpx.Client(
    base_url=GH, timeout=30, headers={"Authorization": f"Bearer {env['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
)
with httpx.Client(timeout=30) as c:
    tok = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    pid = c.post(f"{P}/projects", headers=h, json={"name": f"Phase 5 demo {int(time.time())}", "requirement_text": REQUIREMENT}).json()["id"]
    print("project", pid)

    def wf():
        w = c.get(f"{P}/projects/{pid}/workflow", headers=h).json()
        if w["status"] == "failed":
            raise SystemExit(f"  FAIL workflow failed at {w['current_node']}: {w['error']}")
        return w

    def approve_pending():
        for a in c.get(f"{P}/approvals?status=pending&project_id={pid}", headers=h).json():
            assert c.post(f"{P}/approvals/{a['id']}/decision", headers=h, json={"decision": "approve"}).status_code == 200
            print(f"  ok  approved {a['type']}")

    print("1. stages 1-7 (SRS and architecture approved by this script)")

    def at_ci():
        approve_pending()
        w = wf()
        return w if w["status"] == "interrupted" and (w["pending_interrupt"] or {}).get("kind") == "ci" else None

    w = wait(at_ci, "development stage reached CI wait")

    print("2. the pull request (as GitHub sees it)")
    d = c.get(f"{P}/projects/{pid}/development", headers=h).json()
    assert d["repository"]["full_name"].lower() == REPO.lower(), d["repository"]
    (pr,) = d["pull_requests"]
    slug = c.get(f"{P}/projects/{pid}", headers=h).json()["slug"]
    remote = gh.get(f"/repos/{REPO}/pulls/{pr['number']}").json()
    files = [f["filename"] for f in gh.get(f"/repos/{REPO}/pulls/{pr['number']}/files").json()]
    assert remote["head"]["ref"] == pr["head_branch"] and remote["head"]["ref"].startswith(f"ai/{slug[:40]}/"), remote["head"]["ref"]
    assert remote["base"]["ref"] == "main" and remote["state"] == "open" and not remote["merged"]
    assert any(f.startswith("tests/") for f in files), files
    print(f"  ok  PR #{pr['number']} {remote['html_url']}")
    print(f"  ok  branch {remote['head']['ref']} -> main, files {files}")

    print("3. CI on GitHub (webhook or poller)")
    w = wait(lambda: (lambda x: x if x["status"] == "completed" else None)(wf()), "workflow completed after CI", timeout=1200, every=5)
    d = c.get(f"{P}/projects/{pid}/development", headers=h).json()
    (pr,) = d["pull_requests"]
    assert (w["outcome"], pr["ci_status"]) == ("prs_opened", "success"), (w["outcome"], pr["ci_status"], pr["test_runs"])
    ci_runs = [r for r in pr["test_runs"] if r["source"] == "ci"]
    print(f"  ok  CI {pr['ci_status']}: {ci_runs[0]['total'] - (ci_runs[0]['failed'] or 0)}/{ci_runs[0]['total']} checks passed")
    tasks = c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]
    (task,) = [t for t in tasks if t["id"] == pr["task_id"]]
    assert task["status"] == "in_review", task["status"]
    print(f"  ok  task '{task['title']}' is in_review (a person reviews and merges)")
    assert all(ws["status"] == "destroyed" for ws in d["workspaces"]), d["workspaces"]
    print("  ok  workspace torn down")

    print("4. audit: every tool call recorded")
    execs = c.get(f"{P}/executions?project_id={pid}", headers=h).json()
    total = 0
    for skill in ("code.implement", "tests.write", "pr.submit"):
        e = next(x for x in execs if x["skill"] == skill)
        tools = c.get(f"{P}/executions/{e['id']}", headers=h).json()["tool_invocations"]
        total += len(tools)
        assert tools and all(t["exit_code"] is not None for t in tools if t["decision"] == "allowed"), (skill, tools)
        print(f"  ok  {skill:15} {len(tools)} tool calls: {sorted({t['tool'] for t in tools})}")
    print(f"PHASE 5 DEVELOPMENT OK  project {pid}, PR {remote['html_url']} ({total} audited tool calls)")
