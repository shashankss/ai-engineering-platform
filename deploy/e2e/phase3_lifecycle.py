#!/usr/bin/env python
# Usage (repo root, stack up, Jira configured in .env): python deploy/e2e/phase3_lifecycle.py .env [--restart-worker]
"""Live Phase 3 check: requirement -> Supervisor (A2A) -> SRS artifact -> human approval -> Jira issue tree.

Works against the real supervisor-agent (free OpenRouter models) or deploy/e2e/stub_supervisor.py.
--restart-worker restarts the worker while the run waits for approval, proving the PostgreSQL checkpoint
carries the workflow across a worker restart.
"""

import re
import subprocess
import sys
import time

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
RESTART = "--restart-worker" in sys.argv
P = "http://127.0.0.1:8080/api/v1"
J = env["JIRA_URL"].rstrip("/") + "/rest/api/3"
jauth = (env["JIRA_EMAIL"], env["JIRA_API_TOKEN"])
COMPOSE = ["docker", "compose", "-f", "deploy/docker-compose.yml", "--env-file", sys.argv[1]]
REQUIREMENT = (
    "Build a web to-do application for small teams. Members create tasks with a title, description and due "
    "date. Team leads assign tasks to members. Everyone sees a 'due this week' view. Use a REST API."
)


def wait(fn, what, timeout=600, every=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            print(f"  ok  {what} ({time.time() - t0:.1f}s)")
            return v
        time.sleep(every)
    raise SystemExit(f"  FAIL {what} (timeout {timeout}s)")


with httpx.Client(timeout=30) as c:
    tok = c.post(
        f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}
    ).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    agents = c.get(f"{P}/agents", headers=h).json()
    print("agents:", [(a["name"], a["default_model"], a["skills"]) for a in agents])
    r = c.post(f"{P}/projects", headers=h, json={"name": f"Phase 3 demo {int(time.time())}", "requirement_text": REQUIREMENT})
    pid = r.json()["id"]
    print("project", pid, "workflow:", r.headers.get("x-workflow-status-url"))

    def wf():
        return c.get(f"{P}/projects/{pid}/workflow", headers=h).json()

    def stopped():
        w = wf()
        if w["status"] == "failed":
            raise SystemExit(f"  FAIL workflow failed at {w['current_node']}: {w['error']}")
        return w if w["status"] in ("interrupted", "completed") else None

    print("1. Supervisor: analysis + SRS over A2A")
    w = wait(stopped, "workflow paused for SRS approval")
    assert (w["status"], w["current_node"]) == ("interrupted", "srs_approval"), w
    [approval] = c.get(f"{P}/approvals?status=pending&project_id={pid}", headers=h).json()
    ctx = approval["context"]
    srs = c.get(f"{P}/artifacts/{ctx['srs_artifact_id']}/content", headers=h).json()["srs"]
    print(f"  ok  SRS '{srs['title']}': {len(srs['functional_requirements'])} FRs, {len(srs['acceptance_criteria'])} ACs")

    if RESTART:
        print("2. restart the worker while waiting (durable checkpoint)")
        subprocess.run([*COMPOSE, "restart", "worker"], check=True, capture_output=True)
        print("  ok  worker restarted")

    print("3. human approval -> plan -> Jira")
    d = c.post(f"{P}/approvals/{approval['id']}/decision", headers=h, json={"decision": "approve", "comment": "LGTM"})
    assert d.status_code == 200, d.text
    w = wait(stopped, "workflow completed")
    assert (w["status"], w["outcome"]) == ("completed", "planned"), w
    board = c.get(f"{P}/projects/{pid}/tasks", headers=h).json()
    tasks = board["tasks"]
    kinds = {k: sum(t["kind"] == k for t in tasks) for k in ("epic", "story", "task")}
    print(f"  ok  {len(tasks)} platform tasks {kinds}, {len(board['dependencies'])} dependencies")

    def labelled():
        p = c.get(f"{P}/projects/{pid}", headers=h).json()
        return p["jira"]["label"]

    label = wait(labelled, "project linked to Jira", timeout=120)
    wait(
        lambda: all(t["jira_issue_id"] and not t["jira_sync_dirty"] for t in c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]),
        "all tasks pushed to Jira",
        timeout=300,
    )
    jql = f'project = "{env["JIRA_PROJECT_KEY"]}" AND labels = "{label}"'
    issues = c.post(f"{J}/search/jql", auth=jauth, json={"jql": jql, "fields": ["issuetype", "parent"], "maxResults": 100}).json()["issues"]
    types = sorted(i["fields"]["issuetype"]["name"] for i in issues)
    parents = sum(1 for i in issues if i["fields"].get("parent"))
    print(f"  ok  Jira has {len(issues)} issues, {parents} with a parent; types {types}")
    assert len(issues) == len(tasks), (len(issues), len(tasks))

    execs = c.get(f"{P}/executions?project_id={pid}", headers=h).json()
    tokens = sum(e["prompt_tokens"] + e["completion_tokens"] for e in execs)
    cost = sum(float(e["cost_usd"]) for e in execs)
    print(f"  ok  {len(execs)} executions recorded: {[e['skill'] for e in execs]}, models {sorted({e['model'] for e in execs})}")
    print(f"  ok  usage recorded: {tokens} tokens, ${cost:.4f}; project spent {c.get(f'{P}/projects/{pid}', headers=h).json()['spent_usd']}")
    print(f"PHASE 3 LIFECYCLE OK  project {pid}  Jira label {label}")
