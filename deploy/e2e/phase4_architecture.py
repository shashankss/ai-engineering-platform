#!/usr/bin/env python
# Usage (repo root, stack up): python deploy/e2e/phase4_architecture.py .env
"""Live Phase 4 check: SRS approval -> Engineering Agent designs architecture, data model and API over async A2A
(push callbacks) -> Supervisor validates -> human architecture approval -> ready for development.

The worker is restarted while the Engineering Agent is working on the architecture (use stub agents with
STUB_DELAY_SECONDS, see stub_agents.py, or the real agents on free models): the run must survive it.
"""

import re
import subprocess
import sys
import time

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://localhost:8080/api/v1"
COMPOSE = ["docker", "compose", "-f", "deploy/docker-compose.yml", "--env-file", sys.argv[1]]
REQUIREMENT = (
    "Build a web to-do application for small teams. Members create tasks with a title, description and due "
    "date. Team leads assign tasks to members. Everyone sees a 'due this week' view. Use a REST API."
)


def wait(fn, what, timeout=900, every=2.0):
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
    agents = {a["name"]: a for a in c.get(f"{P}/agents", headers=h).json()}
    print("agents:", {n: (a["default_model"], a["circuit"], a["skills"]) for n, a in agents.items()})
    assert {"supervisor-agent", "engineering-agent"} <= set(agents), "both agents must be registered"
    pid = c.post(f"{P}/projects", headers=h, json={"name": f"Phase 4 demo {int(time.time())}", "requirement_text": REQUIREMENT}).json()["id"]
    print("project", pid)

    def wf():
        w = c.get(f"{P}/projects/{pid}/workflow", headers=h).json()
        if w["status"] == "failed":
            raise SystemExit(f"  FAIL workflow failed at {w['current_node']}: {w['error']}")
        return w

    def approval(kind):
        items = c.get(f"{P}/approvals?status=pending&project_id={pid}", headers=h).json()
        return next((a for a in items if a["type"] == kind), None)

    print("1. Supervisor: analysis + SRS, human SRS approval")
    a = wait(lambda: wf()["status"] == "interrupted" and approval("srs"), "SRS approval requested")
    assert c.post(f"{P}/approvals/{a['id']}/decision", headers=h, json={"decision": "approve"}).status_code == 200

    print("2. Engineering Agent: architecture over async A2A; worker restarted mid-task")
    w = wait(lambda: (lambda x: x if x["status"] == "interrupted" and x["current_node"] == "arch_wait" else None)(wf()), "waiting for architecture.design")
    assert w["pending_interrupt"]["kind"] == "a2a", w
    subprocess.run([*COMPOSE, "restart", "worker"], check=True, capture_output=True)
    print("  ok  worker restarted while the agent works")

    print("3. data model, API, Supervisor validation (each resumes on the agent's push callback)")
    a = wait(lambda: wf()["status"] == "interrupted" and approval("architecture"), "architecture approval requested")
    ctx = a["context"]
    review = c.get(f"{P}/artifacts/{ctx['review_artifact_id']}/content", headers=h).json()["review"]
    arch = c.get(f"{P}/artifacts/{ctx['architecture_artifact_id']}/content", headers=h).json()["arch"]
    print(f"  ok  architecture: {len(arch['components'])} components, {len(arch.get('decisions') or [])} ADRs; "
          f"Supervisor verdict {review['verdict']} with {len(review['findings'])} findings")

    print("4. human architecture approval")
    assert c.post(f"{P}/approvals/{a['id']}/decision", headers=h, json={"decision": "approve", "comment": "Go"}).status_code == 200
    w = wait(lambda: (lambda x: x if x["status"] == "completed" else None)(wf()), "workflow completed")
    project = c.get(f"{P}/projects/{pid}", headers=h).json()
    assert (w["outcome"], project["status"]) == ("architecture_approved", "development"), (w, project["status"])
    print(f"  ok  outcome {w['outcome']}, project status {project['status']}")

    execs = c.get(f"{P}/executions?project_id={pid}", headers=h).json()
    by_skill = {e["skill"]: e for e in execs}
    for skill in ("architecture.design", "schema.design", "api.design", "architecture.validate"):
        e = by_skill[skill]
        d = c.get(f"{P}/executions/{e['id']}", headers=h).json()
        assert e["status"] == "succeeded" and d["a2a_tasks"][0]["state"] == "completed", (skill, e, d["a2a_tasks"])
        print(f"  ok  {skill:22} {e['agent_name']:18} {d['a2a_tasks'][0]['state']}, artifacts {[x['kind'] for x in d['artifacts']]}")
    kinds = sorted({x["kind"] for x in c.get(f"{P}/projects/{pid}/artifacts", headers=h).json()})
    print("  ok  artifacts:", kinds)
    print(f"PHASE 4 ARCHITECTURE OK  project {pid}")
