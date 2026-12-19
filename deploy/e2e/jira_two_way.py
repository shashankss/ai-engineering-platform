#!/usr/bin/env python
# Usage (repo root, stack up, Jira configured in .env): python deploy/e2e/jira_two_way.py .env
"""Live two-way sync check against Jira Cloud.

platform -> Jira (worker push):
- hierarchy mapped to levels;
- labels set;
- a dependency becomes a link;
- a status change becomes a transition.

Jira -> platform (reconcile, or a webhook when one is registered):
- an edit is reflected;
- an issue created in Jira with the label is imported;
- no duplicates on either side.

Issues it creates stay in Jira under the label `aiep-two-way-demo-<timestamp>` for inspection.
"""

import re
import sys
import time

import httpx

env = dict(re.findall(r"^([A-Z_]+)=(.*)$", open(sys.argv[1], encoding="utf-8").read(), re.M))
P = "http://127.0.0.1:8080/api/v1"
J = env["JIRA_URL"].rstrip("/") + "/rest/api/3"
KEY = env["JIRA_PROJECT_KEY"]
jauth = (env["JIRA_EMAIL"], env["JIRA_API_TOKEN"])


def wait(fn, what, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            print(f"  ok  {what} ({time.time() - t0:.1f}s)")
            return v
        time.sleep(2)
    raise SystemExit(f"  FAIL {what} (timeout {timeout}s)")


def jira_issues(c, label):
    r = c.post(f"{J}/search/jql", auth=jauth, json={"jql": f'project = "{KEY}" AND labels = "{label}"', "fields": ["summary", "issuetype", "parent", "status", "issuelinks"], "maxResults": 100})
    r.raise_for_status()
    return {int(i["id"]): i for i in r.json()["issues"]}


with httpx.Client(timeout=30) as c:
    tok = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    pid = c.post(f"{P}/projects", headers=h, json={"name": f"Two-way demo {int(time.time())}", "requirement_text": "Demo plan to verify Jira two-way sync."}).json()["id"]
    mk = lambda **b: c.post(f"{P}/projects/{pid}/tasks", headers=h, json=b).json()  # noqa: E731
    epic = mk(kind="epic", title="Checkout")
    story = mk(kind="story", title="Pay by card", parent_id=epic["id"])
    sub = mk(kind="task", title="Card form", parent_id=story["id"])
    setup = mk(kind="task", title="Set up payment sandbox")
    assert c.post(f"{P}/tasks/{story['id']}/dependencies", headers=h, json={"depends_on_task_id": setup["id"]}).status_code == 201

    print("1. platform -> Jira")
    detail = wait(lambda: (d := c.get(f"{P}/projects/{pid}", headers=h).json())["jira"]["label"] and d, "project labelled")
    label = detail["jira"]["label"]
    print("      label:", label, " search:", detail["jira"]["url"])
    board = wait(lambda: (b := c.get(f"{P}/projects/{pid}/tasks", headers=h).json()) and all(t["jira_issue_id"] and not t["jira_sync_dirty"] for t in b["tasks"]) and b, "all 4 tasks pushed")
    ids = {t["title"]: t["jira_issue_id"] for t in board["tasks"]}
    # Jira's search index lags a few seconds behind creates: wait for it, then insist on exactly 4.
    wait(lambda: len(jira_issues(c, label)) >= 4, "Jira search sees the new issues", timeout=60)
    time.sleep(3)
    issues = jira_issues(c, label)
    assert len(issues) == 4, f"expected 4 issues in Jira, found {len(issues)} (duplicates?)"
    f = {t: issues[i]["fields"] for t, i in ids.items()}
    assert f["Checkout"]["issuetype"]["name"] == "Epic"
    assert int(f["Pay by card"]["parent"]["id"]) == ids["Checkout"]
    assert f["Card form"]["issuetype"]["subtask"] and int(f["Card form"]["parent"]["id"]) == ids["Pay by card"]
    assert "parent" not in f["Set up payment sandbox"] or not f["Set up payment sandbox"]["parent"]
    print("  ok  4 issues: Epic > " + f["Pay by card"]["issuetype"]["name"] + " > " + f["Card form"]["issuetype"]["name"] + ", correct parents, no duplicates")
    wait(lambda: all(d["jira_link_id"] for d in c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["dependencies"]), "dependency pushed as a link")
    links = c.get(f"{J}/issue/{ids['Pay by card']}", auth=jauth, params={"fields": "issuelinks"}).json()["fields"]["issuelinks"]
    blocked_by = [lk for lk in links if str((lk.get("inwardIssue") or {}).get("id")) == str(ids["Set up payment sandbox"])]
    assert blocked_by, f"expected 'Pay by card' is blocked by 'Set up payment sandbox', got {links}"
    print("  ok  'Pay by card' is blocked by 'Set up payment sandbox' in Jira")
    t = next(x for x in board["tasks"] if x["title"] == "Card form")
    c.patch(f"{P}/tasks/{t['id']}", headers={**h, "If-Match": str(t["version"])}, json={"status": "in_progress"}).raise_for_status()
    wait(lambda: c.get(f"{J}/issue/{ids['Card form']}", auth=jauth, params={"fields": "status"}).json()["fields"]["status"]["name"].lower() == "in progress", "platform status change visible in Jira")

    print("2. Jira -> platform (reconcile runs every minute)")
    c.put(f"{J}/issue/{ids['Pay by card']}", auth=jauth, json={"fields": {"summary": "Pay by card (edited in Jira)"}}).raise_for_status()
    tr = c.get(f"{J}/issue/{ids['Pay by card']}/transitions", auth=jauth).json()["transitions"]
    done = next(x for x in tr if x["to"]["name"].lower() == "done")
    c.post(f"{J}/issue/{ids['Pay by card']}/transitions", auth=jauth, json={"transition": {"id": done["id"]}}).raise_for_status()
    got = wait(lambda: (x := c.get(f"{P}/tasks/{story['id']}", headers=h).json())["status"] == "done" and x, "Jira edit reflected in platform", timeout=150)
    assert got["title"] == "Pay by card (edited in Jira)", got["title"]
    print("  ok  title also synced:", got["title"])
    r = c.post(f"{J}/issue", auth=jauth, json={"fields": {"project": {"key": KEY}, "issuetype": {"name": "Task"}, "summary": "Created directly in Jira", "labels": [label], "parent": {"id": str(ids["Checkout"])}}})
    r.raise_for_status()
    imported = wait(lambda: next((t for t in c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"] if t["title"] == "Created directly in Jira"), None), "issue created in Jira imported", timeout=150)
    assert imported["parent_id"] == epic["id"], imported
    print("  ok  imported under the epic")
    time.sleep(20)  # let echoes and Jira's search index settle, then make sure nothing was duplicated either side
    n_platform = len(c.get(f"{P}/projects/{pid}/tasks", headers=h).json()["tasks"])
    n_jira = len(jira_issues(c, label))
    assert n_platform == n_jira == 5, (n_platform, n_jira)
    print(f"  ok  no echo loops / duplicates: platform={n_platform} tasks, Jira={n_jira} issues")
    print("TWO-WAY SYNC OK  project:", pid, " Jira label:", label)
