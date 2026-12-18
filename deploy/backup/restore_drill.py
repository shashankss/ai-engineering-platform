#!/usr/bin/env python
"""Restore drill: prove a backup restores, without touching the running platform.

    python deploy/backup/restore_drill.py backups/<timestamp>

1. checks the backup files against the manifest's SHA-256
2. starts a throwaway postgres:16 container and pg_restores the dump into it
3. compares row counts per table with the manifest (equal or greater: the platform kept running during the
   backup) and checks the schema revision
4. unpacks the artifacts and verifies every artifact row's file exists with the SHA-256 recorded in the
   restored database (proves database and files belong together)
5. removes the throwaway container. Exit code 0 only if everything matched.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup import TABLES, sha256  # noqa: E402

DRILL = "aiep-restore-drill"


def sh(*cmd: str, check: bool = True, input_bytes: bytes | None = None) -> str:
    proc = subprocess.run(list(cmd), input=input_bytes, capture_output=True, check=False)
    if check and proc.returncode != 0:
        raise SystemExit(f"failed: {' '.join(cmd[:5])}: {proc.stderr.decode(errors='replace')[-600:]}")
    return proc.stdout.decode(errors="replace")


def main() -> int:
    src = Path(sys.argv[1])
    manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
    ok = True

    def check(cond: bool, what: str) -> None:
        nonlocal ok
        print(f"  {'ok ' if cond else 'FAIL'} {what}")
        ok = ok and cond

    print(f"restore drill for backup {manifest['created_at']} (alembic {manifest['alembic_revision']})")
    print("1. backup files")
    for name, meta in manifest["files"].items():
        check(sha256(src / name) == meta["sha256"], f"{name} matches its manifest checksum")

    print("2. restore into a throwaway PostgreSQL")
    sh("docker", "rm", "-f", DRILL, check=False)
    sh("docker", "run", "-d", "--name", DRILL, "-e", "POSTGRES_USER=drill", "-e", "POSTGRES_PASSWORD=drill",
       "-e", "POSTGRES_DB=drill", "postgres:16")
    try:
        for _ in range(60):
            if subprocess.run(["docker", "exec", DRILL, "pg_isready", "-U", "drill", "-d", "drill"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(1)
        time.sleep(2)  # the image restarts once after initdb
        for _ in range(30):
            if subprocess.run(["docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-c", "select 1"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(1)
        started = time.monotonic()
        sh("docker", "exec", "-i", DRILL, "pg_restore", "-U", "drill", "-d", "drill", "--no-owner", "--exit-on-error",
           input_bytes=(src / "platform.dump").read_bytes())
        check(True, f"pg_restore completed in {time.monotonic() - started:.1f}s")

        print("3. data")
        rev = sh("docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-At", "-c",
                 "SELECT version_num FROM alembic_version").strip()
        check(rev == manifest["alembic_revision"], f"schema revision {rev}")
        sql = " UNION ALL ".join(f"SELECT '{t}', count(*) FROM {t}" for t in TABLES)
        restored = {}
        for line in sh("docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-At", "-F", "|", "-c", sql).splitlines():
            name, n = line.split("|")
            restored[name] = int(n)
        short = {t: (restored.get(t, 0), n) for t, n in manifest["row_counts"].items() if restored.get(t, 0) < n}
        check(not short, f"row counts: {sum(restored.values())} rows in {len(restored)} tables, none missing"
              + (f" (short: {short})" if short else ""))
        lg = sh("docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-At", "-c",
                "SELECT count(*) FROM lg.checkpoints").strip()
        check(lg.isdigit() and int(lg) > 0, f"LangGraph checkpoints restored ({lg})")
        trigger = sh("docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-At", "-c",
                     "SELECT count(*) FROM pg_trigger WHERE tgname LIKE '%audit%'").strip()
        check(trigger.isdigit() and int(trigger) > 0, "append-only audit trigger restored")

        print("4. artifacts")
        rows = sh("docker", "exec", DRILL, "psql", "-U", "drill", "-d", "drill", "-At", "-F", "|", "-c",
                  "SELECT uri, sha256 FROM artifacts").splitlines()
        with tempfile.TemporaryDirectory() as tmp:
            with tarfile.open(src / "artifacts.tar.gz") as tar:
                tar.extractall(tmp, filter="data")
            bad = []
            for line in rows:
                uri, digest = line.split("|")
                path = Path(tmp) / uri.removeprefix("local:")
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    bad.append(uri)
            check(not bad, f"{len(rows)} artifacts present with matching SHA-256" + (f" (bad: {bad[:5]})" if bad else ""))
    finally:
        sh("docker", "rm", "-f", DRILL, check=False)
    print("RESTORE DRILL OK" if ok else "RESTORE DRILL FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
