#!/usr/bin/env python
"""Back up the platform: PostgreSQL (all schemas, incl. LangGraph checkpoints in `lg`) and the artifact files.

    python deploy/backup/backup.py [--out backups]

Writes backups/<UTC timestamp>/ with:
  platform.dump      pg_dump custom format (restore with pg_restore)
  artifacts.tar.gz   the artifacts volume
  manifest.json      row counts per table, file sizes and SHA-256, versions

Runs against the running Compose stack (docker CLI). Online: pg_dump takes a consistent snapshot; artifacts are
immutable files, so copying them while the platform runs is safe. Redis (queues, locks) and workspaces are
transient and not backed up; OpenProject has its own backup (see docs/operations/runbook.md).
Point-in-time recovery: the production overlay archives WAL to the `walarchive` volume.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PG = "aiep-postgres-1"
ARTIFACTS_VOLUME = "aiep_artifacts"
TABLES = [
    "users", "projects", "requirements", "tasks", "task_dependencies", "agent_definitions", "agent_executions",
    "llm_calls", "tool_invocations", "a2a_tasks", "a2a_messages", "artifacts", "github_repositories",
    "pull_requests", "test_runs", "workflow_runs", "approvals", "audit_events", "webhook_events",
    "external_sync_log", "workspaces",
]


def env() -> dict[str, str]:
    return dict(re.findall(r"^([A-Z_][A-Z0-9_]*)=(.*)$", (ROOT / ".env").read_text(encoding="utf-8"), re.M))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run_to_file(cmd: list[str], target: Path) -> None:
    with target.open("wb") as out:
        proc = subprocess.run(cmd, stdout=out, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise SystemExit(f"failed: {' '.join(cmd[:4])}…: {proc.stderr.decode(errors='replace')[-500:]}")


def counts(user: str, db: str, container: str = PG) -> dict[str, int]:
    sql = " UNION ALL ".join(f"SELECT '{t}', count(*) FROM {t}" for t in TABLES)
    out = subprocess.run(
        ["docker", "exec", container, "psql", "-U", user, "-d", db, "-At", "-F", "|", "-c", sql],
        capture_output=True, text=True, check=True,
    ).stdout
    result = {}
    for line in out.splitlines():
        name, n = line.split("|")
        result[name] = int(n)
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "backups"))
    args = ap.parse_args()
    e = env()
    user, db = e.get("POSTGRES_USER", "platform"), e.get("POSTGRES_DB", "platform")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = Path(args.out) / stamp
    target.mkdir(parents=True)
    rows = counts(user, db)  # before the dump: rows only grow, so the dump has at least these
    run_to_file(["docker", "exec", PG, "pg_dump", "-U", user, "-d", db, "-Fc", "--no-owner"], target / "platform.dump")
    run_to_file(
        ["docker", "run", "--rm", "-v", f"{ARTIFACTS_VOLUME}:/data:ro", "alpine:3.20", "tar", "czf", "-", "-C", "/data", "."],
        target / "artifacts.tar.gz",
    )
    pg_version = subprocess.run(
        ["docker", "exec", PG, "psql", "-U", user, "-d", db, "-At", "-c", "SHOW server_version"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    alembic = subprocess.run(
        ["docker", "exec", PG, "psql", "-U", user, "-d", db, "-At", "-c", "SELECT version_num FROM alembic_version"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    manifest = {
        "created_at": stamp,
        "database": db,
        "postgres_version": pg_version,
        "alembic_revision": alembic,
        "row_counts": rows,
        "files": {
            p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)}
            for p in (target / "platform.dump", target / "artifacts.tar.gz")
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"backup written to {target}")
    print(f"  database: {sum(rows.values())} rows in {len(rows)} tables, alembic {alembic}")
    for name, f in manifest["files"].items():
        print(f"  {name}: {f['bytes']} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
