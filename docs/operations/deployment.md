# Deployment guide

How to run the AI Engineering Platform on one Linux host with Docker Compose, in production mode.

## 1. Host

- Linux with Docker Engine 26+ (volume sub-paths) and Compose v2. 4 CPU / 8 GB RAM is enough for a small team; add 1 CPU and 1 GB per concurrent sandbox (`SANDBOX_CPUS`, `SANDBOX_MEMORY_MB`).
- A DNS name pointing at the host (`PUBLIC_HOST`) and ports 80 and 443 open (Let's Encrypt HTTP challenge).
- Optional, recommended: gVisor (`runsc`) installed and registered with Docker, for the agent sandboxes (`SANDBOX_RUNTIME=runsc`).
- The Docker socket group id (`stat -c %g /var/run/docker.sock`) goes into `DOCKER_SOCKET_GID`.

## 2. Configuration

1. `cp .env.example .env` and edit the **non-secret** settings:
   - `PUBLIC_HOST`, `ACME_EMAIL`, `PUBLIC_BASE_URL=https://<host>`
   - `GITHUB_DEFAULT_REPO`, `BOOTSTRAP_ADMIN_EMAIL`, `JIRA_URL`, `JIRA_EMAIL`, `JIRA_PROJECT_KEY`
   - optional: `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_ROLE_CLAIM`, `OIDC_ROLE_MAP` (SSO); `NOTIFY_WEBHOOK_URL`
   - limits: `AGENT_MAX_INFLIGHT`, `REWORK_MAX_ATTEMPTS`, `APPROVAL_TTL_HOURS`
2. Leave every secret in `.env` empty. Create the secret files instead:
   ```bash
   python deploy/secrets/init.py            # random values for everything the platform generates itself
   ```
   Then write the externally issued secrets into their files (no trailing newline needed):
   - `secrets/openrouter_api_key`: OpenRouter key (free models need "free endpoints" enabled in OpenRouter privacy settings)
   - `secrets/github_token`: fine-grained PAT for the agents' repository. Repository permissions: Contents and Pull requests read/write; Commit statuses read/write; Checks, Actions, Metadata read; Webhooks read/write
   - `secrets/jira_api_token`: the Jira bot account's classic API token (`--from-env` copies `JIRA_API_TOKEN`)
   - SSO only: `secrets/oidc_client_secret` (leave it empty for a public client using PKCE only)
3. `secrets/` is git-ignored. Keep a copy in your password manager or vault; the files are the only place the values exist.

## 3. Start

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.prod.yml --env-file .env up -d --build
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.prod.yml --env-file .env --profile monitoring up -d   # optional
backend/.venv/bin/python deploy/jira/check.py .env   # once: verify the Jira settings (read-only)
```

Check: `https://<host>/api/v1/health/ready` answers `{"status":"ok"}`; sign in as the bootstrap admin (password in `secrets/bootstrap_admin_password`) and change it, or sign in with SSO.

## 4. Connect GitHub

- In the test or product repository, add a webhook: payload URL `https://<host>/api/v1/webhooks/github`, content type JSON, secret = `secrets/github_webhook_secret`, events: pull requests, check suites, check runs, workflow runs, statuses. Without a webhook the platform still sees CI through its poller (every `CI_POLL_SECONDS`).
- Protect the default branch (required reviews/checks) if your plan allows it. The platform never pushes to it and merges only after a recorded human code-review approval.

## 5. Monitoring

With the `monitoring` profile: Prometheus scrapes the API's internal metrics and evaluates the alert rules in `deploy/monitoring/alerts.yml`; Tempo receives traces when `OTEL_EXPORTER_OTLP_ENDPOINT=http://tempo:4318`; Grafana (bound to `127.0.0.1:3000`, reach it with an SSH tunnel) has the "AIEP platform overview" dashboard. Route alerts with Alertmanager to your pager if you need paging.

## 6. Upgrades

```bash
git pull
python deploy/backup/backup.py && python deploy/backup/restore_drill.py backups/<new timestamp>
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.prod.yml --env-file .env up -d --build
```

Migrations run automatically (`migrate` service) before the API and worker start. Running workflow runs resume from their checkpoints.
