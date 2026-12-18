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

**Status:** ✅ **Verified live** on branch `phase-2/openproject` (based on `phase-1/foundation`), against the bundled OpenProject 15.5.1 in our Compose stack (Docker Desktop, office machine). Its exit criterion is met: see "Live verification" below.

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

### Live verification (2026-12-18, Docker Desktop, full stack)
| Check | Result |
|---|---|
| Stack up (`docker compose up -d`): migrate exits 0 (0001→0002), api healthy, worker, traefik, frontend, openproject healthy | ✅ |
| `deploy/smoke.sh` (`BASE_URL=http://localhost:8080`): login → SSE → create project → `project.created` over SSE | ✅ |
| Frontend through Traefik on :8080 | ✅ 200 |
| PostgreSQL integration tests (`tests/integration/test_postgres.py`, throwaway postgres:16) | ✅ 2 passed |
| `alembic upgrade head` / `check` / `downgrade base` on real PostgreSQL 16 | ✅ no drift |
| OpenProject setup automated: `bash deploy/openproject/bootstrap.sh` (bot user, global role, API token → `.env`, signed webhook) | ✅ |
| `tests/integration/test_openproject_live.py` | ✅ 1 passed |
| `deploy/e2e/openproject_two_way.py`: platform → OP (project, 4 WPs with correct types/parent, relation, status change) and OP → platform via signed webhook (edit title + status, import a WP created in OP), no echo loops or duplicates | ✅ |
| `deploy/e2e/openproject_outage.py` (**forced retry**): OpenProject stopped, 3 tasks created, OP restarted → each created exactly once | ✅ (after the fixes below) |
| Backend unit suite after fixes | **95 passed, 3 skipped**. ruff, format, mypy clean |

### Bugs found by the live run (all fixed, each with a regression test)
1. **Login rejected `.local` emails** (`EmailStr` refuses special-use domains): the bootstrap admin `admin@example.local` couldn't log in. Login now takes a plain string.
2. **Parent↔child dependencies**: OpenProject rejects them as circular (422). The platform now rejects them as well (400).
3. **Types missing in new projects**: OpenProject fell back to "Task" for Epic and User story. The bootstrap now enables the platform's types by default.
4. **Webhooks delayed ~5 min**: OpenProject's journal aggregation holds work-package webhooks. The bootstrap sets `journal_aggregation_time_minutes=0` (override with `OPENPROJECT_JOURNAL_AGGREGATION_MINUTES`).
5. **Spurious 412s**: sync bookkeeping bumped the user-facing `version`. Task and project versions are now bumped explicitly on content changes only, and PATCH locks the row.
6. **Duplicates after an outage** (the exit criterion failed at first). Three causes:
   - The link was committed together with later steps, so a later failure (StaleDataError from concurrent project version bumps) rolled it back.
   - The marker search can lag after an OpenProject restart.
   - Push runs overlapped, because arq's `unique` only dedupes one tick.

   Fixes:
   - The link is committed right after the create.
   - The marker lookup falls back to a full project scan.
   - A Redis lock (`lock:openproject_sync`) makes push and reconcile mutually exclusive.
   - An in-flight grace (2 min) applies to creates whose outcome is unknown.
   - An own work package whose webhook arrives before its link is committed is never imported.

### Assumptions: results
- Signature header `X-OP-Signature: sha1=…`: ✅ (webhooks were accepted with 202, signature valid).
- `**` search filter for the marker: ✅ works, but can lag after a restart, so it falls back to a scan.
- `ADDITIONAL__HOST__NAMES` for `http://openproject`: ✅. Webhook to internal `http://api:8000`: ✅.
- Default status names exist: ✅ (`New … On hold, Rejected`; the admin-run bot could perform the transitions used).

### Next recommended action
1. ~~Open and merge the PRs~~: #1 and #2 merged 2026-12-18, CI green on `main`.
2. Phase 3 (OpenRouter + Supervisor) needs the **model slugs and budget** decision.

## 2026-12-18 — Phase 3 (in progress): OpenRouter + Supervisor

**Branch:** `phase-3/supervisor` (from `main` after Phases 1–2 merged). **Models:** free OpenRouter models only (see decisions.md).

### Step 1 delivered: LLM gateway
- `app/integrations/llm/port.py`: `LLMGateway` protocol, `ChatRequest`/`ChatResult`, typed errors (`PaidModelRefused`, `BudgetExceeded`, `StructuredOutputError`).
- `app/integrations/llm/openrouter.py`:
  - Native `models` fallback chain.
  - Exact cost via `usage.include`.
  - Retries on 408/429/5xx/transport errors, honouring Retry-After; errors inside a 200 body and empty completions are retried.
  - Clear messages for 401, 402, 429 and the free-model privacy-policy 404.
  - Free-only guard; structured output with repair.
- `app/services/llm_usage.py`: `ensure_budget` and `record_llm_calls` (`llm_calls` rows, atomic roll-up into the execution and `projects.spent_usd`, `agent.llm_call.completed` / `budget.exceeded` events).
- Settings: `LLM_ALLOW_PAID`, model and fallback slugs (comma-separated). The OpenRouter key is redacted from logs.

### Test results
| Check | Result |
|---|---|
| `pytest` backend | **116 passed, 4 skipped** (21 new gateway/usage tests) |
| ruff, format, mypy | pass |
| **Live OpenRouter** (`tests/integration/test_openrouter_live.py`) | **NOT RUN**: needs the owner's free OpenRouter key |

### Next
1. Owner: create a free key, put it in `.env` as `OPENROUTER_API_KEY`, and enable free endpoints at openrouter.ai/settings/privacy. Then run the live test.
2. Phase 3 steps 2–5: agent framework, Supervisor skills (requirements → SRS → plan), LangGraph stages 1–4, UI.
