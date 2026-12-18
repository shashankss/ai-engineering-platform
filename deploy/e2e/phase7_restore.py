#!/usr/bin/env python
# Usage (repo root, dev stack up): python deploy/e2e/phase7_restore.py .env
"""Real in-place restore test (destructive by design, on a test stack).

backup -> restore drill -> create a marker project AFTER the backup -> restore.py (replaces the live database
and artifacts) -> check: the platform is healthy, row counts equal the backup's, the marker project is gone,
artifact contents served by the API are byte-identical to before, login and the approval list work, and the
worker keeps processing (a new project gets a workflow run).
"""

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
env = dict(re.findall(r"^([A-Z_]+)=(.*)$", (ROOT / sys.argv[1]).read_text(encoding="utf-8"), re.M))
P = "http://127.0.0.1:8080/api/v1"
PY = sys.executable
ok = True


def check(cond: bool, what: str) -> None:
    global ok
    print(f"  {'ok ' if cond else 'FAIL'} {what}")
    ok = ok and cond


def login(c: httpx.Client) -> dict[str, str]:
    r = c.post(f"{P}/auth/login", json={"email": env["BOOTSTRAP_ADMIN_EMAIL"], "password": env["BOOTSTRAP_ADMIN_PASSWORD"]})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def run(*args: str) -> str:
    proc = subprocess.run([PY, *args], cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"FAIL {' '.join(args)}:\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}")
    return proc.stdout


with httpx.Client(timeout=60) as c:
    h = login(c)
    projects_before = {p["id"] for p in c.get(f"{P}/projects?limit=200", headers=h).json()["items"]}
    sample = []  # a few artifacts: id + SHA-256 of the content the API serves
    for pid in list(projects_before)[:10]:
        for a in c.get(f"{P}/projects/{pid}/artifacts", headers=h).json()[:2]:
            body = c.get(f"{P}/artifacts/{a['id']}/content", headers=h).content
            sample.append((a["id"], hashlib.sha256(body).hexdigest()))
    print(f"1. before: {len(projects_before)} projects, {len(sample)} artifacts sampled")

    out = run("deploy/backup/backup.py")
    backup = Path(re.search(r"backup written to (.+)", out).group(1).strip())  # type: ignore[union-attr]
    manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    print(f"2. backup {backup.name}: {sum(manifest['row_counts'].values())} rows")
    drill = run("deploy/backup/restore_drill.py", str(backup))
    check("RESTORE DRILL OK" in drill, "restore drill on the new backup")

    marker = c.post(f"{P}/projects", headers=h, json={"name": f"Restore marker {int(time.time())}", "requirement_text": "Created after the backup; the restore must remove it."}).json()["id"]
    print(f"3. marker project created after the backup: {marker}")

    print("4. restore.py --yes-replace-everything (stops api/worker, replaces database and artifacts)")
    t0 = time.time()
    run("deploy/backup/restore.py", str(backup), "--yes-replace-everything")
    for _ in range(90):
        try:
            if c.get(f"{P}/health/ready").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(2)
    check(c.get(f"{P}/health/ready").json().get("status") == "ok", f"platform healthy again ({time.time() - t0:.0f}s after the restore started)")

    print("5. after")
    h = login(c)
    check(True, "admin login works")
    projects_after = {p["id"] for p in c.get(f"{P}/projects?limit=200", headers=h).json()["items"]}
    check(projects_after == projects_before, f"same {len(projects_after)} projects as before the backup")
    check(marker not in projects_after, "the project created after the backup is gone")
    same = sum(1 for aid, digest in sample if hashlib.sha256(c.get(f"{P}/artifacts/{aid}/content", headers=h).content).hexdigest() == digest)
    check(same == len(sample), f"{same}/{len(sample)} artifacts served byte-identical")
    from importlib import util

    spec = util.spec_from_file_location("backup", ROOT / "deploy/backup/backup.py")
    mod = util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    rows = mod.counts(env.get("POSTGRES_USER", "platform"), env.get("POSTGRES_DB", "platform"))
    diff = {t: (rows[t], n) for t, n in manifest["row_counts"].items() if t != "audit_events" and rows.get(t) != n}
    check(not diff, "row counts equal the backup's (audit_events may grow: the restore itself is audited)" + (f" diff={diff}" if diff else ""))
    check(c.get(f"{P}/approvals?status=pending", headers=h).status_code == 200, "approval list works")
    probe = c.post(f"{P}/projects", headers=h, json={"name": f"Post-restore probe {int(time.time())}", "requirement_text": "Worker check after restore."}).json()["id"]
    for _ in range(30):
        w = c.get(f"{P}/projects/{probe}/workflow", headers=h).json()
        if w and w["status"] != "queued":
            break
        time.sleep(2)
    check(bool(w) and w["status"] != "queued", f"the worker picks up new work ({w['status'] if w else None}, {w['current_node'] if w else None})")
    print("PHASE 7 RESTORE OK" if ok else "PHASE 7 RESTORE FAILED")
    sys.exit(0 if ok else 1)
