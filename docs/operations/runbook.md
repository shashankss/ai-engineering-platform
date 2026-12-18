# Operations runbook

Commands assume the repository root, `C="docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.prod.yml --env-file .env"` in production (drop the second `-f` in development).

## Backups

| What | How | Where |
|---|---|---|
| Platform database (projects, tasks, approvals, audit log, executions, workflow checkpoints in schema `lg`) | `python deploy/backup/backup.py` (pg_dump, online) | `backups/<UTC timestamp>/platform.dump` |
| Artifact files (SRS, designs, reviews, reports) | same script | `backups/<ts>/artifacts.tar.gz` |
| Continuous WAL (production overlay) | `archive_command` copies every WAL segment | volume `aiep_walarchive` |
| Secrets | your vault / password manager | never in backups |
| OpenProject | `docker compose exec openproject bash -c 'openproject run backup'` (its own tool) | inside the OpenProject volume |
| Code | GitHub | n/a |

Schedule `backup.py` daily (cron/systemd timer) and copy `backups/` and the WAL volume off the host. Redis (queues, locks) and workspaces are transient by design.

## Restore

1. **Always prove the backup first:** `python deploy/backup/restore_drill.py backups/<ts>`. It restores into a throwaway PostgreSQL and checks checksums, row counts, the schema revision, workflow checkpoints, the audit trigger, and every artifact's SHA-256 against the restored database. It must print `RESTORE DRILL OK`.
2. **Restore in place** (stops api and worker; replaces the database and artifacts; runs migrations; starts again):
   `python deploy/backup/restore.py backups/<ts> --yes-replace-everything`
3. After the restore: check `/api/v1/health/ready`. Workflow runs that were waiting resume from their checkpoints. Agent tasks started after the backup are reconciled (lost tasks fail and can be retried from the project page). Re-run the OpenProject sync ("Sync now") to reconcile work packages.
4. **Point in time:** restore a base backup made with `pg_basebackup` plus the WAL archive (`restore_command = 'cp /walarchive/%f %p'`, `recovery_target_time = '…'`). The logical dumps from `backup.py` cannot replay WAL.

Last drill: see `docs/progress.md` (Phase 7).

## Secret rotation

```bash
python deploy/secrets/init.py --rotate mcp_token_secret,mcp_admin_token,tool_audit_token,sandbox_runner_token,agent_a2a_token
$C up -d          # services re-read their secret files on start
```

- `jwt_secret`: rotating it signs everyone out (tokens expire anyway after `ACCESS_TOKEN_TTL_MINUTES`).
- `postgres_password`: run `ALTER ROLE <user> PASSWORD '<new>'` in PostgreSQL first, then rotate the file (it also regenerates `database_url`).
- `github_token` / `openrouter_api_key`: issue a new one at the provider, write the file, `$C up -d api worker mcp-gateway supervisor-agent engineering-agent`, then revoke the old one.
- `github_webhook_secret`: update the repository webhook at the same time.

## Common incidents

| Symptom | Look at | Fix |
|---|---|---|
| A workflow shows **failed** | Project page → workflow error; Execution History | Fix the cause (key, token permission, outage), then "Retry from last step". |
| Run stuck **waiting for an agent** | `aiep_agent_executions` metric, Agent Control Center circuit state | Agent down: `$C ps`, `$C logs <agent>`; the reconciler fails lost tasks after `A2A_RECONCILE_AFTER_SECONDS`. |
| Run waiting **agent_busy** for long | `AGENT_MAX_INFLIGHT`, other projects' active work | Normal under load (first come, first served). Raise the limit if the agents can take it. |
| Run waiting for **CI** for long | the PR on GitHub | No CI configured: the poller ends the wait after `CI_TIMEOUT_MINUTES`. Webhook missing: the poller covers it. |
| **Intervention** approval | its reason in the Approval Center | Approve (try again), request changes (give directions) or reject (task blocked). |
| Merge failed (conflict) | the PR on GitHub | Resolve the conflict on the branch, then approve the intervention to retry the merge. |
| Push refused 403 | gateway logs: "Write access to repository not granted" | The GitHub token lacks Contents: write on that repository. |
| Logins answer 429 | `LOGIN_MAX_FAILURES` / `LOGIN_LOCKOUT_SECONDS` | Wait for the window, or delete `login:fail:*` keys in Redis after checking for an attack. |
| Alerts | Prometheus / Grafana | See the rule's summary in `deploy/monitoring/alerts.yml`. |

## Disaster recovery

New host → install Docker → clone the repository → restore `secrets/` from your vault → copy the latest backup → `$C up -d postgres redis` → `restore.py` → `$C up -d`. Target: RPO 24 h with daily dumps (minutes with WAL shipping), RTO about 1 h.
