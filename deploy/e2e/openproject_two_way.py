#!/usr/bin/env python
# Usage (repo root, stack up, OpenProject bootstrapped): python deploy/e2e/openproject_two_way.py .env
"""Live two-way sync check: platform -> OpenProject (worker push) and OpenProject -> platform (signed webhook)."""
import asyncio, os, re, sys, time
import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://localhost:8080/api/v1"
OP = "http://localhost:8081/api/v3"
opauth = ("apikey", env["OPENPROJECT_API_KEY"])

def wait(fn, what, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            print(f"  ok  {what} ({time.time()-t0:.1f}s)")
            return v
        time.sleep(1)
    raise SystemExit(f"  FAIL {what} (timeout {timeout}s)")

with httpx.Client(timeout=20) as c:
    tok = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    pid = c.post(f"{P}/projects", headers=h, json={"name": f"Two-way demo {int(time.time())}", "requirement_text": "Demo plan to verify OpenProject two-way sync."}).json()["id"]
    mk = lambda **b: c.post(f"{P}/projects/{pid}/tasks", headers=h, json=b).json()
    epic = mk(kind="epic", title="Checkout")
    story = mk(kind="story", title="Pay by card", parent_id=epic["id"])
    story2 = mk(kind="story", title="Order confirmation email", parent_id=epic["id"])
    bug = mk(kind="task", title="Set up payment sandbox")
    assert c.post(f"{P}/tasks/{story['id']}/dependencies", headers=h, json={"depends_on_task_id": bug["id"]}).status_code == 201
    print("1. platform -> OpenProject")
    detail = wait(lambda: (d := c.get(f"{P}/projects/{pid}", headers=h).json())["openproject"]["project_id"] and d, "project linked")
    op_pid = detail["openproject"]["project_id"]
    board = wait(lambda: (b := c.get(f"{P}/projects/{pid}/tasks", headers=h).json()) and all(t["openproject_id"] and not t["openproject_sync_dirty"] for t in b["tasks"]) and b, "all 4 tasks pushed")
    ids = {t["title"]: t["openproject_id"] for t in board["tasks"]}
    wps = {w["id"]: w for w in c.get(f"{OP}/projects/{op_pid}/work_packages", auth=opauth, params={"filters": '[{"status":{"operator":"*","values":[]}}]'}).json()["_embedded"]["elements"]}
    assert len(wps) == 4, f"expected 4 WPs in OpenProject, found {len(wps)} (duplicates?)"
    s = wps[ids["Pay by card"]]
    assert s["_links"]["type"]["title"] == "User story" and s["_links"]["parent"]["href"].endswith(f"/{ids['Checkout']}")
    assert wps[ids["Checkout"]]["_links"]["type"]["title"] == "Epic"
    print("  ok  4 work packages, correct types and parent, no duplicates")
    wait(lambda: all(d["openproject_relation_id"] for d in c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["dependencies"]), "dependency pushed as relation")
    rels = c.get(f"{OP}/relations", auth=opauth, params={"filters": '[{"involved":{"operator":"=","values":["%d"]}}]' % ids['Set up payment sandbox']}).json()["_embedded"]["elements"]
    assert any(r["type"] == "blocks" for r in rels), rels
    # platform status change -> OP
    t = next(x for x in board["tasks"] if x["title"] == "Checkout")
    c.patch(f"{P}/tasks/{t['id']}", headers={**h, "If-Match": str(t["version"])}, json={"status": "in_progress"}).raise_for_status()
    wait(lambda: c.get(f"{OP}/work_packages/{ids['Checkout']}", auth=opauth).json()["_links"]["status"]["title"] == "In progress", "platform status change visible in OpenProject")

    print("2. OpenProject -> platform (webhook)")
    statuses = {st["name"]: st["id"] for st in c.get(f"{OP}/statuses", auth=opauth).json()["_embedded"]["elements"]}
    wp = c.get(f"{OP}/work_packages/{ids['Pay by card']}", auth=opauth).json()
    r = c.patch(f"{OP}/work_packages/{wp['id']}", auth=opauth, json={"lockVersion": wp["lockVersion"], "subject": "Pay by card (edited in OpenProject)", "_links": {"status": {"href": f"/api/v3/statuses/{statuses['On hold']}"}}})
    r.raise_for_status()
    got = wait(lambda: (x := c.get(f"{P}/tasks/{story['id']}", headers=h).json())["status"] == "blocked" and x, "OpenProject edit reflected in platform", timeout=40)
    assert got["title"] == "Pay by card (edited in OpenProject)"
    print("  ok  title also synced:", got["title"])
    d = c.get(f"{P}/projects/{pid}", headers=h).json()
    print("  ok  project health now:", d["health"])
    # created in OP -> imported
    types = {t["name"]: t["id"] for t in c.get(f"{OP}/projects/{op_pid}/types", auth=opauth).json()["_embedded"]["elements"]}
    c.post(f"{OP}/projects/{op_pid}/work_packages", auth=opauth, json={"subject": "Created directly in OpenProject", "_links": {"type": {"href": f"/api/v3/types/{types['Bug']}"}}}).raise_for_status()
    wait(lambda: any(t["title"] == "Created directly in OpenProject" for t in c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"]), "work package created in OpenProject imported", timeout=40)
    time.sleep(8)  # let echoes settle, then make sure nothing was duplicated either side
    n_platform = len(c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"])
    n_op = c.get(f"{OP}/projects/{op_pid}/work_packages", auth=opauth, params={"filters": '[{"status":{"operator":"*","values":[]}}]'}).json()["total"]
    assert n_platform == n_op == 5, (n_platform, n_op)
    print(f"  ok  no echo loops / duplicates: platform={n_platform} tasks, OpenProject={n_op} work packages")
    print("TWO-WAY SYNC OK  project:", pid, " OpenProject project:", op_pid)
