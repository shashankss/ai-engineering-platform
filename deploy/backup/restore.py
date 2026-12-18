#!/usr/bin/env python
"""Restore a backup INTO THE RUNNING PLATFORM (destructive: replaces the database and the artifact files).

    python deploy/backup/restore_drill.py backups/<timestamp>     # always prove the backup first
    python deploy/backup/restore.py backups/<timestamp> --yes-replace-everything

Steps: stop api and worker -> recreate the database -> pg_restore -> replace the artifacts volume -> run
migrations (a backup from an older schema is upgraded) -> start api and worker. Workflow runs resume from their
restored checkpoints; anything after the backup time is lost (use WAL archives for point-in-time recovery,
see docs/operations/runbook.md).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup import ARTIFACTS_VOLUME, PG, ROOT, env, sha256  # noqa: E402

COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "docker-compose.yml"), "--env-file", str(ROOT / ".env")]


def sh(*cmd: str, input_bytes: bytes | None = None) -> None:
    print("  $", " ".join(cmd[:6]), "…" if len(cmd) > 6 else "")
    proc = subprocess.run(list(cmd), input=input_bytes, capture_output=True)
    if proc.returncode != 0:
        raise SystemExit(f"failed: {proc.stderr.decode(errors='replace')[-600:]}")


def main() -> int:
    if len(sys.argv) < 2 or "--yes-replace-everything" not in sys.argv:
        print(__doc__)
        return 2
    src = Path(sys.argv[1])
    import json

    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    for name, meta in manifest["files"].items():
        if sha256(src / name) != meta["sha256"]:
            raise SystemExit(f"{name} does not match its manifest checksum: not restoring")
    e = env()
    user, db = e.get("POSTGRES_USER", "platform"), e.get("POSTGRES_DB", "platform")
    print(f"restoring backup {manifest['created_at']} into database {db}")
    sh(*COMPOSE, "stop", "api", "worker")
    sh("docker", "exec", PG, "psql", "-U", user, "-d", "postgres", "-c", f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
    sh("docker", "exec", PG, "psql", "-U", user, "-d", "postgres", "-c", f'CREATE DATABASE "{db}" OWNER "{user}"')
    sh("docker", "exec", "-i", PG, "pg_restore", "-U", user, "-d", db, "--no-owner", "--exit-on-error",
       input_bytes=(src / "platform.dump").read_bytes())
    sh("docker", "run", "--rm", "-i", "-v", f"{ARTIFACTS_VOLUME}:/data", "alpine:3.20", "sh", "-c",
       "find /data -mindepth 1 -delete && tar xzf - -C /data", input_bytes=(src / "artifacts.tar.gz").read_bytes())
    sh(*COMPOSE, "run", "--rm", "migrate")
    sh(*COMPOSE, "start", "api", "worker")
    print("restore complete; check /api/v1/health/ready and the Approval Center")
    return 0


if __name__ == "__main__":
    sys.exit(main())
