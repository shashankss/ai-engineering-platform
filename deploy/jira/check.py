#!/usr/bin/env python
# Usage (repo root): backend/.venv/Scripts/python deploy/jira/check.py .env      (Linux/macOS: backend/.venv/bin/python)
"""Check the Jira settings in .env against the real Jira project, before turning the sync on.

Read-only: it creates nothing. Reports the account, project, issue types, workflow statuses, priorities and link
type, and says which platform names would not be found (with the fallback the sync would use). Never prints the
API token.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from app.domain.enums import Priority, TaskStatus  # noqa: E402
from app.integrations.jira.client import JiraClient  # noqa: E402
from app.integrations.jira.mapping import Vocabulary  # noqa: E402
from app.integrations.jira.port import TrackerError  # noqa: E402


def load_env(path: str) -> dict[str, str]:
    text = Path(path).read_text(encoding="utf-8")
    return {k: v.strip().strip('"') for k, v in re.findall(r"^([A-Z_]+)=(.*)$", text, re.M)}


def ok(msg: str) -> None:
    print(f"  ok    {msg}")


def warn(msg: str) -> None:
    print(f"  warn  {msg}")


def fail(msg: str) -> None:
    print(f"  FAIL  {msg}")


async def main(env_path: str) -> int:
    env = load_env(env_path)
    missing = [k for k in ("JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_PROJECT_KEY") if not env.get(k)]
    if missing:
        fail(f"not set in {env_path}: {', '.join(missing)}")
        return 1
    vocab = Vocabulary.from_overrides(
        json.loads(env.get("JIRA_STATUS_MAP") or "{}"),
        json.loads(env.get("JIRA_TYPE_MAP") or "{}"),
        json.loads(env.get("JIRA_PRIORITY_MAP") or "{}"),
    )
    key = env["JIRA_PROJECT_KEY"]
    c = JiraClient(env["JIRA_URL"], env["JIRA_EMAIL"], env["JIRA_API_TOKEN"], key)
    problems = 0
    try:
        print(f"Jira {env['JIRA_URL']} project {key}")
        try:
            info = await c.check()
        except TrackerError as exc:
            fail(f"cannot read the project: {exc}")
            print("        Check JIRA_URL, JIRA_EMAIL, the token (a classic API token, not one 'with scopes'),")
            print("        and that this account can browse the project.")
            return 1
        ok(f"signed in; project '{info['name']}' ({'team' if info['style'] == 'next-gen' else 'company'}-managed)")

        types = {t.lower() for t in info["issue_types"]}  # type: ignore[union-attr]
        print("Issue types:", ", ".join(info["issue_types"]))  # type: ignore[arg-type]
        meta = await c._request("GET", f"/rest/api/3/project/{key}")
        if not any(t.get("subtask") for t in meta.get("issueTypes", [])):
            fail("no sub-task issue type: tasks under stories cannot be created")
            problems += 1
        if vocab.types["epic"].lower() not in types:
            fail(
                f"no {vocab.types['epic']} issue type: the platform hierarchy needs it (stories hang under epics). "
                "Use a Jira Software project (Scrum or Kanban), not a Service Management project"
            )
            problems += 1
        for kind, name in vocab.types.items():
            if kind == "epic" and name.lower() not in types:
                continue
            if name.lower() in types:
                ok(f"{kind:<7} -> {name}")
            elif "task" in types:
                warn(f"{kind:<7} -> {name} not in this project; the sync falls back to Task")
            else:
                fail(f"{kind:<7} -> {name} not in this project and there is no Task type")
                problems += 1

        statuses: set[str] = set()
        for entry in await c._request("GET", f"/rest/api/3/project/{key}/statuses"):
            statuses |= {str(s["name"]) for s in entry.get("statuses", [])}
        print("Workflow statuses:", ", ".join(sorted(statuses)))
        lower = {s.lower() for s in statuses}
        for st in TaskStatus:
            candidates = vocab.status_candidates(st)
            hit = next((n for n in candidates if n.lower() in lower), None)
            if hit == candidates[0]:
                ok(f"{st.value:<11} -> {hit}")
            elif hit:
                warn(f"{st.value:<11} -> {candidates[0]} missing; falls back to {hit}")
            else:
                warn(f"{st.value:<11} -> {candidates[0]} missing; Jira keeps the issue's status for this one")
        print("        (set JIRA_STATUS_MAP to use other names, e.g. {\"in_review\": \"Code Review\"})")

        prio = {str(p["name"]).lower() for p in await c._request("GET", "/rest/api/3/priority")}
        for p in Priority:
            name = vocab.priority_out(p)
            (ok if name.lower() in prio else warn)(f"priority {p.value:<8} -> {name}")
        task_type = next((t for t in meta.get("issueTypes", []) if str(t["name"]).lower() == "task"), None)
        if task_type is not None and "priority" not in await c._fields_for(str(task_type["id"])):
            warn("the Priority field is not on this project's screens: priorities will not be synced")

        links = await c._request("GET", "/rest/api/3/issueLinkType")
        names = {str(lt["name"]).lower() for lt in links.get("issueLinkTypes", [])}
        link = env.get("JIRA_LINK_TYPE") or "Blocks"
        if link.lower() in names:
            ok(f"link type {link}")
        else:
            fail(f"link type {link!r} not found; dependencies will not sync")
            problems += 1

        if env.get("JIRA_WEBHOOK_SECRET"):
            ok("JIRA_WEBHOOK_SECRET set (register the webhook as described in deploy/jira/README.md)")
        else:
            warn("no JIRA_WEBHOOK_SECRET: Jira changes arrive through the reconcile job (about a minute)")
    finally:
        await c.aclose()
    print("RESULT:", "OK" if problems == 0 else f"{problems} problem(s)")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else ".env")))
