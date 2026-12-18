#!/usr/bin/env python
# Usage (repo root, stack up, GITHUB_TOKEN set, stub agents running with STUB_BUGGY_FIRST=1, see stub_agents.py):
#   python deploy/e2e/phase6_lifecycle.py .env
"""Phase 6 exit criterion, live: the full lifecycle (stages 1-17) on a small requirement with human approvals.

This script plays the humans: it approves the SRS, the architecture, each code review, the release and the
deployment (the bootstrap admin may decide every type). With STUB_BUGGY_FIRST=1 the first implementation has a
deliberate bug, so the run must go through QA failure -> rework bug -> code.fix -> green CI before review.
"""

import re
import sys
import time

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://127.0.0.1:8080/api/v1"
if not env.get("GITHUB_TOKEN"):
    raise SystemExit("GITHUB_TOKEN is not set in .env (fine-grained PAT for the test repo); see .env.example")
REPO = env.get("GITHUB_DEFAULT_REPO") or "shashankss/aiep-sandbox"
REQUIREMENT = "A tiny Python utility library for a calculator: an add function for two integers, with unit tests."
APPROVE = {"srs", "architecture", "code_review", "security", "release", "deployment"}

gh = httpx.Client(base_url="https://api.github.com", timeout=30, headers={"Authorization": f"Bearer {env['GITHUB_TOKEN']}"})
with httpx.Client(timeout=30) as c:
    tok = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    pid = c.post(f"{P}/projects", headers=h, json={"name": f"Phase 6 demo {int(time.time())}", "requirement_text": REQUIREMENT}).json()["id"]
    print("project", pid)
    decided: list[str] = []
    seen_nodes: list[str] = []
    t0 = time.time()
    while time.time() - t0 < 3600:
        w = c.get(f"{P}/projects/{pid}/workflow", headers=h).json()
        if w["current_node"] and (not seen_nodes or seen_nodes[-1] != w["current_node"]):
            seen_nodes.append(w["current_node"])
            print(f"  .. {w['current_node']} ({w['status']}, {time.time() - t0:.0f}s)")
        if w["status"] == "failed":
            raise SystemExit(f"FAIL workflow failed at {w['current_node']}: {w['error']}")
        if w["status"] == "completed":
            break
        for a in c.get(f"{P}/approvals?status=pending&project_id={pid}", headers=h).json():
            if a["type"] not in APPROVE:
                raise SystemExit(f"FAIL unexpected {a['type']} approval: {a['context'].get('reason')}")
            r = c.post(f"{P}/approvals/{a['id']}/decision", headers=h, json={"decision": "approve", "comment": "e2e"})
            if r.status_code == 200:
                decided.append(a["type"])
                print(f"  ok  approved {a['type']}")
        time.sleep(5)
    else:
        raise SystemExit("FAIL timeout")

    print("checks")
    ok = True

    def check(cond: bool, what: str) -> None:
        global ok
        print(f"  {'ok ' if cond else 'FAIL'} {what}")
        ok = ok and cond

    project = c.get(f"{P}/projects/{pid}", headers=h).json()
    check((w["outcome"], project["status"]) == ("completed", "completed"), f"outcome {w['outcome']}, project {project['status']}")
    check(decided[:2] == ["srs", "architecture"] and decided[-2:] == ["release", "deployment"] and "code_review" in decided, f"human approvals: {decided}")
    d = c.get(f"{P}/projects/{pid}/development", headers=h).json()
    for pr in d["pull_requests"]:
        remote = gh.get(f"/repos/{REPO}/pulls/{pr['number']}").json()
        check(remote["merged"] and pr["state"] == "merged", f"PR #{pr['number']} merged on GitHub ({remote['html_url']})")
        sources = [(r["source"], r["status"]) for r in pr["test_runs"]]
        print(f"       CI runs: {sources}")
    delivery = c.get(f"{P}/analytics/delivery?project_id={pid}", headers=h).json()
    print(f"       delivery: {delivery}")
    tasks = c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]
    bugs = [t for t in tasks if t["kind"] == "bug"]
    check(bool(bugs) and all(b["status"] == "done" for b in bugs), f"rework bugs created and closed: {[b['title'] for b in bugs]}")
    check(delivery["ci"]["first_time_pass_rate"] is not None and delivery["ci"]["first_time_pass_rate"] < 1, "a deliberately failing first CI run was reworked")
    arts = {a["kind"] for a in c.get(f"{P}/projects/{pid}/artifacts", headers=h).json()}
    check("deploy_doc" in arts, f"deployment document produced; artifacts: {sorted(arts)}")
    print("PHASE 6 LIFECYCLE OK" if ok else "PHASE 6 LIFECYCLE FAILED", pid)
    sys.exit(0 if ok else 1)
