#!/usr/bin/env python
"""Create the Docker secret files for docker-compose.prod.yml in ./secrets (git-ignored). Never prints values.

    python deploy/secrets/init.py              # generate random values for every missing secret
    python deploy/secrets/init.py --from-env   # take values from .env where present (migrating a dev setup)
    python deploy/secrets/init.py --rotate mcp_token_secret,tool_audit_token   # replace these with new values

Externally issued secrets (OpenRouter key, GitHub token, OpenProject API key) cannot be generated: they come
from .env with --from-env, or are written by hand into secrets/<name>. Existing files are left alone unless
rotated. On Linux the files are created with mode 0600.
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "secrets"
GENERATED = [
    "postgres_password",
    "jwt_secret",
    "bootstrap_admin_password",
    "agent_a2a_token",
    "github_webhook_secret",
    "openproject_webhook_secret",
    "mcp_token_secret",
    "mcp_admin_token",
    "sandbox_runner_token",
    "tool_audit_token",
]
EXTERNAL = ["openrouter_api_key", "github_token", "openproject_api_key", "oidc_client_secret"]
DERIVED = ["database_url", "service_tokens"]


def read_env() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        return {}
    return dict(re.findall(r"^([A-Z_][A-Z0-9_]*)=(.*)$", path.read_text(encoding="utf-8"), re.M))


def write(name: str, value: str) -> None:
    path = OUT / name
    path.write_text(value, encoding="utf-8", newline="")
    if os.name != "nt":
        path.chmod(0o600)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-env", action="store_true", help="use values from .env where present")
    ap.add_argument("--rotate", default="", help="comma-separated secret names to replace with new values")
    args = ap.parse_args()
    env = read_env() if args.from_env else {}
    rotate = {r.strip() for r in args.rotate.split(",") if r.strip()}
    OUT.mkdir(exist_ok=True)
    report: list[str] = []

    for name in GENERATED:
        if (OUT / name).exists() and name not in rotate:
            report.append(f"kept      {name}")
            continue
        value = env.get(name.upper()) if name not in rotate else None
        weak = not value or "change-me" in value or len(value) < 24
        write(name, secrets.token_urlsafe(36) if weak else value)  # type: ignore[arg-type]
        report.append(f"{'rotated' if name in rotate else 'from .env' if not weak else 'generated'} {name}")
    for name in EXTERNAL:
        if (OUT / name).exists():
            report.append(f"kept      {name}")
        elif env.get(name.upper()):
            write(name, env[name.upper()])
            report.append(f"from .env {name}")
        else:
            write(name, "")
            report.append(f"EMPTY     {name}  (write the real value into secrets/{name})")

    pg_user = env.get("POSTGRES_USER") or read_env().get("POSTGRES_USER", "platform")
    pg_db = env.get("POSTGRES_DB") or read_env().get("POSTGRES_DB", "platform")
    password = (OUT / "postgres_password").read_text(encoding="utf-8")
    write("database_url", f"postgresql+asyncpg://{pg_user}:{password}@postgres:5432/{pg_db}")
    a2a = (OUT / "agent_a2a_token").read_text(encoding="utf-8")
    write("service_tokens", f"supervisor-agent:{a2a},engineering-agent:{a2a}")
    report += ["derived   database_url", "derived   service_tokens"]
    print("\n".join(report))
    print(f"secrets written to {OUT} (values not shown)")
    if (OUT / "postgres_password").exists() and "postgres_password" in rotate:
        print("NOTE: a new postgres_password must also be set in the database (ALTER ROLE) before restarting.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
