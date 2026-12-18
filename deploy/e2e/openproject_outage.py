#!/usr/bin/env python
# Usage (repo root, stack up, OpenProject bootstrapped): python deploy/e2e/openproject_outage.py .env
# Stops and restarts the openproject container. Never point this at a shared or production stack.
"""Forced-retry check: create tasks while OpenProject is down; after it returns each exists exactly once."""
import re, subprocess, sys, time
import httpx
env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P, OP = "http://localhost:8080/api/v1", "http://localhost:8081/api/v3"
C = ["docker", "compose", "-f", "deploy/docker-compose.yml", "--env-file", ".env"]
opauth = ("apikey", env["OPENPROJECT_API_KEY"])
c = httpx.Client(timeout=20)
h = {"Authorization": "Bearer " + c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]}
pid = c.post(f"{P}/projects", headers=h, json={"name": f"Outage demo {int(time.time())}", "requirement_text": "Verify retries during an OpenProject outage."}).json()["id"]
t0 = time.time()
while not c.get(f"{P}/projects/{pid}", headers=h).json()["openproject"]["project_id"]:
    time.sleep(1)
op_pid = c.get(f"{P}/projects/{pid}", headers=h).json()["openproject"]["project_id"]
subprocess.run(C + ["stop", "openproject"], check=True, capture_output=True)
print("OpenProject stopped")
titles = ["Outage task A", "Outage task B", "Outage task C"]
for t in titles:
    c.post(f"{P}/projects/{pid}/tasks", headers=h, json={"kind": "task", "title": t}).raise_for_status()
time.sleep(15)
board = c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]
print("during outage:", [(t["title"][-1], t["openproject_sync_dirty"], (t["openproject_sync_error"] or "")[:40]) for t in board])
assert all(t["openproject_sync_dirty"] and t["openproject_id"] is None for t in board), "should stay queued for retry"
subprocess.run(C + ["start", "openproject"], check=True, capture_output=True)
print("OpenProject restarting...")
t1 = time.time()
while time.time() - t1 < 600:
    board = c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]
    if all(t["openproject_id"] and not t["openproject_sync_dirty"] for t in board):
        break
    time.sleep(5)
print(f"recovered after {time.time()-t1:.0f}s:", [(t["title"][-1], t["openproject_id"], t["openproject_sync_error"]) for t in board])
wps = c.get(f"{OP}/projects/{op_pid}/work_packages", auth=opauth, params={"filters": '[{"status":{"operator":"*","values":[]}}]'}).json()["_embedded"]["elements"]
subjects = sorted(w["subject"] for w in wps)
print("OpenProject has:", subjects)
assert subjects == sorted(titles), "duplicates or missing work packages"
assert len({t["openproject_id"] for t in board}) == 3
print("FORCED RETRY OK: each task created exactly once")
