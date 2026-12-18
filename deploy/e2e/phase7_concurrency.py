#!/usr/bin/env python
# Usage (repo root, stack up with AGENT_MAX_INFLIGHT set, GITHUB_TOKEN set, stub agents running):
#   python deploy/e2e/phase7_concurrency.py .env
"""Phase 7 exit criterion, live: three projects run at the same time through the full lifecycle (stages 1-17)
on real GitHub, sharing the agents under the per-agent concurrency limit. The script plays the humans and
approves every request; it samples the agents' in-flight delegated tasks to check the limit holds."""

import re
import sys
import time
from collections import Counter

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://127.0.0.1:8080/api/v1"
LIMIT = int(env.get("AGENT_MAX_INFLIGHT") or 4)
REPO = env.get("GITHUB_DEFAULT_REPO") or "shashankss/aiep-sandbox"
gh = httpx.Client(base_url="https://api.github.com", timeout=30, headers={"Authorization": f"Bearer {env['GITHUB_TOKEN']}"})

with httpx.Client(timeout=30) as c:
    tok = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    stamp = int(time.time())
    resume = next((x.split("=", 1)[1] for x in sys.argv[2:] if x.startswith("--resume=")), "")
    pids = resume.split(",") if resume else [  # --resume=pid1,pid2,pid3 watches projects already started
        c.post(f"{P}/projects", headers=h, json={"name": f"Concurrent {stamp}-{i}", "requirement_text": f"Tiny calculator library #{i}: add two integers, with tests."}).json()["id"]
        for i in range(3)
    ]
    print("projects", pids, f"(agent limit {LIMIT})")
    peak: Counter[str] = Counter()
    t0 = time.time()
    done: set[str] = set()
    while time.time() - t0 < 3600 and len(done) < 3:
        for a in c.get(f"{P}/approvals?status=pending", headers=h).json():
            if a["project_id"] in pids:
                if a["type"] == "intervention":
                    raise SystemExit(f"FAIL intervention needed: {a['context'].get('reason')}")
                c.post(f"{P}/approvals/{a['id']}/decision", headers=h, json={"decision": "approve", "comment": "e2e"})
        active = Counter(
            e["agent_name"] for e in c.get(f"{P}/executions?status=waiting", headers=h).json() if e["project_id"] in pids
        )
        for agent, n in active.items():
            peak[agent] = max(peak[agent], n)
        for pid in pids:
            w = c.get(f"{P}/projects/{pid}/workflow", headers=h).json()
            if w["status"] == "failed":
                raise SystemExit(f"FAIL {pid} failed at {w['current_node']}: {w['error']}")
            if w["status"] == "completed" and pid not in done:
                done.add(pid)
                print(f"  ok  project {pid[-6:]} completed ({w['outcome']}) after {time.time() - t0:.0f}s")
        time.sleep(4)

    ok = len(done) == 3
    print(f"  {'ok ' if ok else 'FAIL'} {len(done)}/3 projects completed in {time.time() - t0:.0f}s")
    for agent, n in sorted(peak.items()):
        good = n <= LIMIT
        ok = ok and good
        print(f"  {'ok ' if good else 'FAIL'} {agent}: peak {n} delegated tasks in flight (limit {LIMIT})")
    merged = 0
    for pid in pids:
        project = c.get(f"{P}/projects/{pid}", headers=h).json()
        d = c.get(f"{P}/projects/{pid}/development", headers=h).json()
        for pr in d["pull_requests"]:
            merged += bool(gh.get(f"/repos/{REPO}/pulls/{pr['number']}").json().get("merged"))
        ok = ok and project["status"] == "completed"
    print(f"  {'ok ' if merged == 6 else 'FAIL'} {merged}/6 pull requests merged on GitHub")
    ok = ok and merged == 6
    print("PHASE 7 CONCURRENCY OK" if ok else "PHASE 7 CONCURRENCY FAILED")
    sys.exit(0 if ok else 1)
