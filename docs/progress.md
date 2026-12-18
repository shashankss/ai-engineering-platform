# Progress Log

## 2026-12-18 — Phase 0: Architecture and contracts

**Status:** Complete. Awaiting owner approval to start Phase 1.

### Environment inspection
- Repository was empty (branch `main`, no commits).
- Host: Windows 11, Python 3.14.7, Node 24.20, npm 11.19, git 2.53.
- **Docker is not installed.** The Compose stack can't be run on this host yet.
- No credentials configured for OpenRouter, GitHub or OpenProject. No integration has been tested yet.

### Delivered
- `docs/architecture/system-architecture.md`
- `docs/architecture/integration-design.md`
- `docs/architecture/data-model.md` (initial ERD + indexes)
- `docs/architecture/api-contracts.md` (REST, SSE, event envelope, jobs, A2A surface)
- `docs/implementation-plan.md`
- `AGENTS.md`, `.env.example`, `.gitignore`, `README.md`
- `deploy/docker-compose.yml` (draft, **not yet run**: no Docker on host. Replaced in Phase 1)

### Verification
- Docs only, so there are no automated tests in this phase.
- `deploy/docker-compose.yml` parses as valid YAML (js-yaml). It has **not** been validated with `docker compose config` because Docker is missing.
- The Mermaid diagrams have not been machine-rendered yet. Check them in GitHub/VS Code preview.

### Blockers / decisions needed
See "Open decisions needed from the owner" in `docs/implementation-plan.md`.

### Next recommended action
Install Docker Desktop (WSL2 backend), confirm the open decisions, then start Phase 1, task 1 (repo scaffold + CI).

---

## 2026-12-18 — Phase 1: Foundation

**Status:** Code complete on branch `phase-1/foundation`. **The Docker Compose stack has not been run** (Docker isn't installed on the dev host), and the PostgreSQL integration tests haven't been run (no PostgreSQL available).

### Delivered
- **Backend** (`backend/`, FastAPI, Python ≥3.12):
  - Settings from env, with a startup check that rejects weak or placeholder JWT secrets outside dev/test.
  - Structured JSON logging (structlog) with secret redaction: sensitive keys, known secret values, and bearer/JWT/`sk-`/GitHub token patterns. Request ID / trace ID on every request.
  - RFC 9457 problem+json errors.
  - Auth: argon2id password hashing, JWT access tokens, a bootstrap admin from env, and opaque service tokens for agents. RBAC `viewer < member < approver < admin`. Service tokens are **always rejected** by human-only endpoints.
  - Full ERD as SQLAlchemy models (21 tables, including `idempotency_keys`). VARCHAR+CHECK enums, partial unique indexes for external IDs, optimistic version columns.
  - Alembic initial migration, including a PostgreSQL trigger that makes `audit_events` append-only (only the `published` outbox flag may flip from false to true).
  - Transactional outbox (`audit_events`) → relay (SKIP LOCKED on PostgreSQL) → Redis Stream `events` → SSE `GET /api/v1/events/stream` (resumable).
  - API: health live/ready, auth login/me, projects create (202, `Idempotency-Key`, `Location`) / list (cursor pagination, filters) / detail (summary + latest requirement) / timeline, analytics overview.
  - arq worker with the outbox relay cron job (every second, unique).
- **Frontend** (`frontend/`, React 19 + TS + Vite + TanStack Query): login, sidebar shell for all 7 modules, Portfolio (summary tiles, project table, create-from-requirement form with an idempotency key), Project workspace (requirement, live activity timeline). Fetch-based SSE client with reconnect and `Last-Event-ID`. Pages for later phases are labelled placeholders.
- **Deploy:** backend and frontend Dockerfiles (non-root; nginx-unprivileged with CSP and security headers). `deploy/docker-compose.yml` with traefik (file provider, **no Docker socket mount**), frontend, a one-shot `migrate`, api, worker, postgres, redis and minio. Later-phase services sit behind profiles. `deploy/smoke.sh` and a `Makefile`.
- **CI:** `.github/workflows/ci.yml` runs backend lint, format, mypy and pytest **against a real PostgreSQL 16 service**, frontend lint, typecheck, test and build, and `docker compose config`. Pre-commit hooks are included.

### Test results (run on this host, Windows 11, Python 3.14.7, Node 24.20)
| Check | Result |
|---|---|
| `pytest` (backend) | **46 passed, 2 skipped** (the skips are the PostgreSQL integration tests; `TEST_POSTGRES_URL` not set) |
| `ruff check` / `ruff format --check` | pass |
| `mypy --strict app` | pass (33 files) |
| `alembic upgrade head` / `check` / `downgrade base` (SQLite) | pass, no drift between models and migration |
| `alembic upgrade head --sql` (PostgreSQL dialect) | generates DDL including JSONB, CHECKs, partial indexes and the append-only trigger (`docs/architecture/schema-postgres.sql`) |
| Exit criterion: "creating a project emits an SSE event" | **verified** by `tests/unit/test_sse_e2e.py`, which uses a real uvicorn server, real HTTP streaming, SQLite and in-process fake Redis |
| `vitest` (frontend) | 2 passed (SSE parser; login → portfolio flow) |
| `eslint`, `tsc --noEmit`, `vite build` | pass |
| `docker compose up` + `make smoke` | **NOT RUN**: Docker not installed |
| PostgreSQL integration tests (trigger, CHECK constraints, migration on PG) | **NOT RUN** locally. They will run in CI |

### Decisions made during Phase 1
- The Phase 0 DESC indexes were changed to plain indexes. PostgreSQL scans them backwards, and plain indexes keep `alembic check` reliable.
- Traefik uses the file provider instead of the Docker provider, so the Docker socket isn't mounted.
- The SSE client uses `fetch` streaming because `EventSource` can't send an `Authorization` header.
- Project creation runs in one transaction (project, requirement, audit events, idempotency record).

### Known gaps / follow-ups
- TS API types are hand-written. Generate them from OpenAPI once the API grows (Phase 2).
- The outbox relay polls every second. `LISTEN/NOTIFY` could be added later if latency matters.
- Docker image builds are untested.

### Next recommended action
1. Install Docker Desktop (WSL2) **or** provide a PostgreSQL + Redis instance, then run `make up && make smoke` and the integration tests (`TEST_POSTGRES_URL=... pytest -m integration`).
2. Push `phase-1/foundation` and open a PR so CI runs the PostgreSQL tests.
3. Start Phase 2 (OpenProject integration). This needs the OpenProject decision (bundled container vs existing instance).

---

## 2026-12-18 — Phase 2: OpenProject integration

**Status:** Code complete on branch `phase-2/openproject` (based on `phase-1/foundation`). OpenProject is **bundled** in our Compose stack (the owner's decision). **Not yet run against a live OpenProject** (no Docker on this host).

### Delivered
- `ProjectTracker` port + `OpenProjectClient` adapter (API v3 HAL+JSON, apikey basic auth, retries with backoff and `Retry-After`, typed errors, cached status/priority/type lookups, a closed-inclusive status filter, pagination).
- Configurable vocabulary mapping (status/type/priority) with stock-OpenProject defaults and JSON overrides in env.
- Two-way sync engine (`app/services/openproject_sync.py`): row-level outbox push, duplicate-safe creates, lockVersion conflict retry, dependency → relation sync, inbound apply with echo suppression, import of work packages created in OpenProject, a periodic reconciler.
- Webhook intake `POST /api/v1/webhooks/openproject`: HMAC verification (`X-OP-Signature`), deduplication, persist-then-ack, rejected calls audited. The worker processes the webhooks.
- Task APIs: create (hierarchy rules epic → story → task/bug), list as a board, get, PATCH with `If-Match`, dependencies with cycle detection, "sync now".
- Project health rules (green/amber/red from blocked ratio and sync errors) with `project.health_changed` events.
- Worker cron jobs: push every 5 s, webhooks every 2 s, reconcile every 5 min.
- Migration `0002` (sync-state columns plus a partial index on dirty tasks).
- UI: the Project Workspace task tree (kinds, status select, dependency hints, per-task sync chip with links to OpenProject, add-task form with parent/kind rules and a "blocked by" option), OpenProject link/sync status and a "Sync now" button.
- Compose: `openproject` (15, all-in-one) is now a default service on :8081 with a healthcheck. `deploy/openproject/README.md` covers bot user, least-privilege role, API token and webhook setup.

### Test results (this host)
| Check | Result |
|---|---|
| `pytest` backend | **87 passed, 3 skipped** (2 PostgreSQL + 1 live OpenProject) |
| New coverage | client against HAL fixtures (14), sync engine against the in-memory tracker (14: hierarchy, adoption, echo no-op, lost-create dedupe, conflict retry, permanent vs retryable errors, relations, inbound apply, local-wins, import, reconcile idempotency), task API + webhooks (13) |
| ruff, ruff format, mypy --strict | pass |
| `alembic upgrade` / `check` / `downgrade` (SQLite) | pass |
| Frontend vitest | 3 passed. eslint, tsc, build pass |
| **Live OpenProject round trip** (`tests/integration/test_openproject_live.py`) | **NOT RUN**: needs Docker + bundled OpenProject + API key |
| Phase 2 exit criterion ("a manual plan syncs both ways without duplicates after a forced retry") | verified against the in-memory tracker only. **Must be confirmed live** |

### Assumptions to verify on a live instance
- The webhook signature header is `X-OP-Signature: sha1=<hex>` (sha256 also accepted).
- The `search` filter with operator `**` finds the `aiep-ref:` marker in descriptions.
- `OPENPROJECT_ADDITIONAL__HOST__NAMES` lets the worker call `http://openproject` from inside the network.
- OpenProject allows webhooks to the internal `http://api:8000` address.
- The default status names (`Scheduled`, `In testing`, `On hold`, `Rejected`) exist and the bot's role may perform those transitions.

### Next recommended action
1. On a machine with Docker: `make up`, follow `deploy/openproject/README.md`, then run `pytest -m integration -k openproject` and a manual two-way check in the UI. Fix any assumption above that turns out wrong.
2. Open PRs (`phase-1/foundation → main`, then `phase-2/openproject`) so CI runs the PostgreSQL tests.
3. Phase 3 (OpenRouter + Supervisor) needs the **model slugs and budget** decision.
