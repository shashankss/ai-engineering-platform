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

## 2026-12-18 — Phase 3: OpenRouter + Supervisor

**Branch:** `phase-3/supervisor`. **Models:** free OpenRouter models only (see decisions.md).
**Status:** ✅ Steps 1–5 complete. The full lifecycle was verified live on the Docker stack (home machine), with the real Supervisor container replaced by the same agent code running a **scripted LLM**. **Pending: one real run on free OpenRouter models**, which needs the owner's key.

### Home machine environment (2026-12-18, session 2)
- Windows 11, Python 3.14.7 (`py`, no `python` on PATH), Node 24.14 / npm 11.9, Docker Desktop 29.2.1 (CLI on PATH, daemon started on demand). Ports 80/8080/8081 free; `HTTP_PORT=8080` kept for parity with the office machine.
- **Smart App Control is on.** It blocks freshly downloaded unsigned native modules (SQLAlchemy's Cython extension, mypyc-compiled mypy, rolldown's `.node`, libpq). Workarounds that leave the OS policy alone are in decisions.md. PostgreSQL tests run in a Linux container.
- Checkout health before any change: backend 116 passed / 4 skipped, frontend 3 passed, lint/type/build clean. New `.env` with fresh secrets. Stack up, OpenProject healthy in ~90 s, `bootstrap.sh` OK, smoke OK, `openproject_two_way.py` OK, live OpenProject test 1 passed.

### Step 1 (previous session): LLM gateway
`OpenRouterGateway` (fallback chain, retries, free-only guard, structured output + repair, exact cost). **Moved to `agents/aiep_agents/common/llm/`** in step 2 (agents call LLMs; the platform records reported usage).

### Steps 2–5 delivered
- **`contracts/` (`aiep-contracts`)**: A2A v0.3 subset (Agent Card, Message/Part/Task/Artifact, JSON-RPC), `SkillRequest`/`SkillResult`/`SkillFailure`/`LLMUsage`, Supervisor schemas (`RequirementAnalysis`, `SRS`, `WorkPlan` with validators: unique ids, resolvable refs, no parent/child deps, no cycles, ≤ 60 items).
- **Agent framework (`agents/aiep_agents/common`)**: `BaseAgent` (skill registry, Agent Card, input validation, `MeteredGateway` per request that enforces the orchestrator's cost limit and keeps usage on failure), A2A JSON-RPC server (`message/send` blocking and non-blocking, `tasks/get`, `tasks/cancel`, `messageId` dedupe, bearer auth, public card), versioned prompt loader with strict rendering and untrusted-data fencing, JSON logging with secret scrubbing.
- **Supervisor agent**: skills `requirements.analyze`, `srs.generate` (with revision from reviewer feedback), `plan.decompose`. Prompts in `prompts/<skill>/v1.md`. Runs as the `supervisor-agent` service (no tools network). Starts without a key and reports a clear error per call.
- **Platform**:
  - `AgentClient` port + `A2AHttpClient` (retries transport/5xx with the same `messageId`).
  - Agent registry from `AGENT_REGISTRY_URLS` (cards → `agent_definitions`, skill-based routing).
  - `run_skill` records `agent_executions` (attempt N), `a2a_tasks` + outbound/inbound `a2a_messages` summaries, `llm_calls` and cost roll-ups, and events.
  - `ArtifactStore` port + local-volume adapter.
  - Approvals service (human-only decisions, `changes_requested`).
  - Migration `0003`: run bookkeeping, `queued`, `changes_requested`, `analysis`/`plan` artifact kinds.
- **LangGraph lifecycle graph v1** (`app/workflows/`):
  - Nodes: intake → analyze → srs → **srs_approval interrupt** → op_project → plan → done.
  - Request-changes loop (bounded); reject blocks the project.
  - In-node retries for transient agent failures; failed runs retry from the checkpoint.
  - `plan.applied` marker for idempotent replay.
  - PostgreSQL checkpointer (schema `lg`). Dispatcher, run job, stale-run recovery and registry refresh are worker cron jobs.
- **API**: workflow status/retry, approvals (list/get/decide), agents, executions (+ detail), artifacts (+ content). Project creation queues the workflow.
- **UI**:
  - Project page: workflow stage tracker (waiting-for link, error, retry), SRS viewer, plan preview tabs.
  - **Approval Center**: SRS review with approve / request changes (comment required) / reject. Hidden for non-approvers.
  - **Agent Control Center v1**: agents from their cards with model and skills; executions with status, attempt, model, tokens, cost, duration and errors; per-execution LLM calls and A2A trail.
- **Deploy/CI**: backend and agents images built with the `contracts` extra build context. `supervisor-agent` is a default service. Shared `artifacts` volume. CI gains an `agents` job. New env: `AGENT_A2A_TOKEN`, `AGENT_REGISTRY_URLS`, `WORKFLOW_AUTOSTART`, `SRS_APPROVAL_REQUIRED`, `SRS_MAX_REVISIONS`, `ARTIFACTS_DIR`.

### Test results (home machine)
| Check | Result |
|---|---|
| Backend `pytest` | **142 passed, 4 skipped** (skips: 2 PG + workflow-on-PG, which run in CI/container; live OpenProject needs env) |
| New backend coverage | workflow graph end to end (22: happy path, request changes, reject, revision limit, approver-only, not-waiting 409, failure + retry from checkpoint, in-node retry, agent unreachable, budget guard, remaining budget passed, no agent, plan replay ×2, approval replay, run lock, exclusive claim, stale recovery), A2A client/stores/registry/agents API (21), usage accounting (4) |
| Agents `pytest` | **50 passed, 2 skipped** (live OpenRouter tests): A2A server (card, auth, blocking/non-blocking, dedupe, cancel, JSON-RPC errors, failure usage), skills, metering, golden prompt files, contract validators, gateway (moved) |
| ruff / format / mypy --strict | pass (backend, agents, contracts) |
| `alembic upgrade/check/downgrade` (SQLite) incl. new CHECK values | pass |
| Frontend vitest | **7 passed** (+4: SRS review and change request, approver-only buttons, agents/executions, workflow retry). eslint, tsc, build pass |
| Live: migration 0003 on PostgreSQL 16 (stack) | ✅ |
| Live: worker uses `AsyncPostgresSaver`, `lg.*` tables created; registry discovered `supervisor-agent` over A2A | ✅ |
| Live: real supervisor without a key → run `failed` with "OPENROUTER_API_KEY is not set…", execution recorded | ✅ |
| Live: `deploy/e2e/phase3_lifecycle.py --restart-worker` with `stub_supervisor.py` (real agent code, scripted LLM): requirement → analysis + SRS over A2A → approval interrupt → **worker restarted** → approve → plan → 7 tasks → 7 OpenProject work packages (2 epics, 3 stories, 2 tasks, 5 parent links), 3 executions with usage | ✅ |
| PostgreSQL integration (`test_postgres.py` + `test_workflow_postgres.py`, Linux container + throwaway postgres:16) | ✅ **3 passed**: append-only trigger, CHECK constraints (incl. 0003 values), and the **workflow survives a worker restart**: interrupt on worker 1, decision with no worker running, completion on worker 2 with a fresh pool, nothing redone |
| **Real free-model run** (`agents/tests/integration/test_supervisor_live.py`, `phase3_lifecycle.py` against the real agent) | **NOT RUN**: needs `OPENROUTER_API_KEY` |

### Phase 3 exit criterion
"A real requirement produces an SRS artifact and a work-package tree in OpenProject, and the costs are recorded": **met end to end with a scripted LLM**. The real-model run is a one-command check once the key is in `.env` (see Next).

### Next
1. Owner: put the free key in `.env` (`OPENROUTER_API_KEY`), enable free endpoints at openrouter.ai/settings/privacy, `docker compose ... up -d supervisor-agent`, then:
   - `cd agents && OPENROUTER_TEST_API_KEY=<key> .venv/Scripts/python -m pytest -m integration -s`
   - `python deploy/e2e/phase3_lifecycle.py .env`
2. Phase 4: Engineering Agent + async A2A (non-blocking send, push callbacks, reconciler), architecture stages 5–7.

---

## 2026-12-18 — Phase 4: A2A + Engineering Agent

**Branch:** `phase-4/engineering` (stacked on `phase-3/supervisor`). **Status:** ✅ Steps 1–4 complete. The exit criterion was verified live on the Docker stack with both agents running their real code and a **scripted LLM**. **Pending: a run on real free models** (needs the owner's OpenRouter key).

### Delivered
- **Async A2A**:
  - Agents: `message/send` accepts `pushNotificationConfig`; the terminal Task is POSTed to the orchestrator with `X-A2A-Notification-Token` (3 retries).
  - Platform:
    - `delegation` service: submit is idempotent per run/step/revision; complete is idempotent and re-queues the waiting run; collect.
    - Callback endpoint authenticated by a per-task token (only the hash is stored), internal network only.
    - `a2a_reconcile_job` polls `tasks/get` for quiet tasks; lost tasks become retryable.
    - Early-callback race handled in the runner.
    - Per-agent circuit breaker.
  - Contract tests against the official `a2a-sdk` v0.3 models (Agent Card, SendMessageRequest, Task, GetTaskRequest).
- **Engineering Agent** (`agents/aiep_agents/engineering`): skills `architecture.design` (components, ADRs, security, deployment, requirement mapping, Mermaid diagram), `schema.design`, `api.design`. Versioned prompts with golden tests. Free model `nvidia/nemotron-3-ultra-550b-a55b:free` with fallbacks. `engineering-agent` service (core + tools networks). Shared `common/service.py` for agent services.
- **Supervisor**: new skill `architecture.validate` (verdict, findings with severity, requirement coverage).
- **Graph v2 (stages 5–7)**:
  - arch → schema → api → Supervisor review: `revise` loops up to 2 times, then the human sees it anyway.
  - Architecture approval: request changes up to 3 times; reject blocks the project; approve moves the project to `development`.
  - Each delegation is a submit/wait node pair; a `halt` node fails the run and retries from the failed step.
- Migration `0004`: `a2a_tasks.result`, `idempotency_key` (partial unique), artifact kind `review`.
- **UI**:
  - Architecture viewer (components, ADRs, requirement mapping, security/deployment, Mermaid source, data model, API table, Supervisor review with findings and coverage gaps) on the project page and in the Approval Center for `architecture` approvals.
  - **Execution History** page (filters, totals, per-execution LLM calls, A2A trail and produced artifacts).
  - Workflow tracker shows stages 5–7 and "waiting for an agent".
  - Circuit state on agent cards.

### Test results (home machine)
| Check | Result |
|---|---|
| Backend `pytest` | **157 passed, 4 skipped** (+15 in `test_architecture.py`: callbacks end to end, callback auth/idempotency, worker restart while the agent works, idempotent submit, Supervisor revise loop, auto-revision limit, request changes/reject, halt + human retry, in-graph retry, reconciler with lost callback, reconciler with lost task, early-callback race, circuit breaker; Phase 3 workflow tests now run the full graph) |
| Agents `pytest` | **63 passed, 2 skipped**: engineering skills, `architecture.validate`, golden prompts (4 new), push notifications + retries, **a2a-sdk v0.3 contract tests**, service without a key |
| Frontend vitest | **9 passed** (+2: architecture approval with review findings, Execution History totals and artifacts). eslint, tsc, build pass |
| ruff / format / mypy --strict | pass (backend, agents, contracts). Correction: CI on the PRs caught one E501 (Phase 4) and one PT018 (Phase 3) in backend tests, fixed in `ae784c1` / `5b2878b` |
| GitHub CI on PRs #3 and #4 (after the lint fixes): backend (incl. PostgreSQL 16 service), agents, frontend, compose | ✅ all green; **#3 and #4 merged to `main` (`daae854`)** |
| PostgreSQL integration (Linux container + postgres:16): migrations 0001-0004, trigger, CHECKs, workflow surviving a worker restart through stages 1-7 | ✅ **3 passed** |
| Live stack: migration 0004 on PG; registry discovered `supervisor-agent` + `engineering-agent`; smoke OK | ✅ |
| Live: `/api/v1/internal/*` blocked at Traefik (418 from `noop@internal`), reachable on the core network | ✅ (after restarting Traefik, see decisions) |
| Live: `deploy/e2e/phase4_architecture.py` with `stub_agents.py` (real agent code, scripted LLM, 12 s per skill): SRS approval → `architecture.design` over async A2A → **worker restarted while the agent worked** → push callbacks resume schema, API and Supervisor review → architecture approval → project `development`; 4 executions `succeeded` with completed A2A tasks and linked artifacts | ✅ |
| Real free-model run (`agents` integration tests, `phase3_lifecycle.py`, `phase4_architecture.py` against the real agents) | **NOT RUN**: needs `OPENROUTER_API_KEY` |

### Phase 4 exit criterion
"Architecture docs are produced by the Engineering Agent, validated by the Supervisor and approved in the UI, and the workflow survives a worker restart mid-task": **met with scripted LLMs** (live) and on real PostgreSQL (integration test). Note: the brief's "Claude" Engineering Agent runs on the best free model by the owner's choice; switch with `ENGINEERING_MODEL` + `LLM_ALLOW_PAID=true`.

### Next
1. Owner: add the free OpenRouter key and run the real-model checks listed above.
2. ~~Open and merge the PRs~~: #3 and #4 merged 2026-12-18, CI green.
3. Phase 5 (GitHub + MCP + sandboxes) needs the **GitHub auth decision** (GitHub App vs fine-grained PAT, and a test repo). See decisions.md → Pending.

## 2026-12-18 — Phase 5: GitHub + MCP + sandboxes

**Branch:** `phase-5/github` (from `main` after the Phase 3/4 merge). **Status:** ✅ Steps 1–5 built and tested. The tool chain and sandbox isolation are **verified live** on the Docker stack. **Pending: the real GitHub run** (branch → commit → PR → CI on `shashankss/aiep-sandbox`), which needs the owner's fine-grained PAT in `.env` (`GITHUB_TOKEN`). The script for it is ready: `deploy/e2e/phase5_development.py`.

### Owner decisions used
- GitHub auth: **fine-grained PAT on the owner's account**, scoped to one repo. Test repo created: private `shashankss/aiep-sandbox` (README + `pytest` CI workflow, first run green).

### Delivered
- **Sandbox runner** (`sandbox/`, new service, the only holder of the Docker socket). One container per workspace, created through the Docker Engine API:
  - non-root uid 10001, read-only root filesystem, `CapDrop: ALL`, `no-new-privileges`, CPU/memory/pids limits, private IPC, `/tmp` tmpfs;
  - mounts only its own workspace (a **sub-path** of the shared `aiep_workspaces` volume), never host paths or the socket;
  - sits on the internal `aiep_sandbox` network. The **egress proxy** (CONNECT only, host + port allow-list, every decision logged) is the only way out;
  - commands run as argv (no shell), wrapped in `timeout -s KILL`, output tail-limited; a reaper removes containers after their TTL.
- **MCP gateway** (`mcp/`, new service, official MCP Python SDK 2.3, streamable HTTP):
  - tools: `read_file`, `write_file`, `delete_file`, `list_dir`, `search`, `run_command`, `git_status`, `git_diff`, `git_commit`, `push`, `open_pull_request`, `get_checks`. **No merge tool**;
  - per-execution **tool tokens** (HMAC-signed claims in `contracts/aiep_contracts/tooltoken.py`), minted by the worker and bound to one workspace, repo, branch and agent execution, expiring after 2 h;
  - **policy gate**: paths stay in the workspace (no `..`, absolute paths, symlink escapes or `.git`), command allow/deny lists (shells, git, curl, docker, sudo… always denied; no custom package indexes), pushes only to the token's branch under `ai/<project>/`, never to protected branches, PRs only into the base branch;
  - **audit before execution**: each call (allowed or denied, with the reason) is recorded on the platform first. If the audit is unreachable, the call is refused. Contents are stored as size + hash only;
  - git runs in the gateway against a git dir **outside the sandbox's view** (`/gitdirs/<id>`), with hooks/fsmonitor disabled. The GitHub token goes through git's environment config, never on a command line, in a remote URL or in `.git/config`. Agents never get it.
- **Engineering skills** `code.implement`, `tests.write` (bounded LLM tool loops; they offer only workspace tools, no commit/push/PR; files and commands are recorded as evidence) and `pr.submit` (deterministic commit → push → open PR, idempotent). LLM gateway gained tool calling. New prompts with golden files.
- **Platform**:
  - GitHub REST adapter (read-only: repo, PRs, check runs + statuses);
  - repository link API, validated on GitHub (exists, token can push);
  - signed GitHub webhooks (`X-Hub-Signature-256`, deduplicated by delivery id, processed in the worker) plus a **CI poller** for missed webhooks or setups GitHub cannot reach, with a CI timeout;
  - CI is applied once per PR head SHA and creates a `test_runs` row;
  - internal tool-audit API (blocked at Traefik from outside);
  - migration 0005: `workspaces` table, audit columns, PR details, one repo shared by several projects.
- **Workflow stages 8–11**: `done → repo` (waits for a link, or uses `GITHUB_DEFAULT_REPO`) `→ pick_task` (ready task whose dependencies are done) `→ workspace → implement → tests → pr → ci_wait → task_result`, at most `DEV_MAX_TASKS_PER_RUN` per run.
  - Agent steps reuse the Phase 4 async delegation. The tool token is bound to each new execution and is never stored (the A2A trail keeps input names only).
  - The PR is recorded from GitHub's own view, not the agent's claim.
  - CI pass sets the task to `in_review` (a person merges). CI failure sets it to `blocked` (rework is Phase 6).
  - `DEVELOPMENT_STAGE_ENABLED=false` keeps the Phase 4 ending.
- **UI**: Development section on the project page (repository link, PRs with CI status and test runs, sandbox test runs, workspaces); workflow panel shows stages 8–11 and the repository/CI waits; execution details list tool calls with denials.
- **CI**: new `mcp` and `sandbox` jobs.

### Test results (home machine)
| Check | Result |
|---|---|
| Backend `pytest` | **176 passed, 5 skipped** (+16 `test_development.py`: whole stage with webhook CI, CI failure, repository wait, link validation, dependencies, halt + retry resumes the failed step, workspace errors, not-configured message, webhook intake (signature, duplicate, unconfigured), CI webhooks replayed twice apply once, poller and timeout, PR merged event, tool audit API; +3 adapter tests) |
| Agents `pytest` | **74 passed, 2 skipped** (+11: tool loops, tools outside the skill's set refused, bad arguments, denials fed back, step limit, gateway down = retryable, pr.submit flow and failure, token hidden, golden prompts, OpenRouter tool-calling wire) |
| MCP gateway `pytest` | **60 passed, 1 skipped** (the symlink-escape test needs symlink privileges on Windows; runs in Linux CI): path traversal and `.git`, commands, protected-branch pushes, tokens, every call audited / no audit no call, real git against a local bare remote (commit, push, idempotent PR, retry continues from the pushed branch, planted hooks never run), MCP over streamable HTTP with valid/invalid tokens, admin API, client paths |
| Sandbox `pytest` | **29 passed**: container spec locked down, workspace id validation, idempotent ensure, exec + timeout + output limits, cwd confinement, reaper, proxy allow/deny with real sockets |
| Frontend vitest | **12 passed** (+3: repository link with validation error then PR with CI, workflow waiting for CI, tool calls with denials). eslint, tsc, build pass |
| ruff / format / mypy --strict | pass (backend, agents, contracts, mcp, sandbox) |
| PostgreSQL integration (Linux container + postgres:16): migrations 0001-0005, trigger, CHECKs, workflow surviving a worker restart | ✅ **3 passed** (2 skipped: live GitHub / OpenProject need credentials) |
| Live: migration 0005 on PostgreSQL; smoke OK; `/api/v1/internal/tool-invocations` blocked from outside (418) | ✅ |
| Live: `deploy/e2e/phase5_sandbox.py` (real clone + sandbox): uid 10001, no capabilities, no-new-privileges, no Docker socket, only `/workspace` mounted, other workspaces invisible, read-only rootfs, workspace writable, no direct egress, non-allow-listed host 403 at the proxy, pypi.org reachable, `pip` works, command killed at its timeout | ✅ all 18 checks |
| Live: `deploy/e2e/phase5_tools.py` (real MCP client → gateway → platform audit in PostgreSQL → sandbox) | ✅ pytest passes in the sandbox; `..`, `curl` and `.git/hooks` denied; 9/9 calls recorded against the agent execution, denials with reasons, no file contents stored. **Found and fixed a real bug**: a trailing slash made the API answer 307 and the gateway (correctly) refused every call |
| Live: `deploy/e2e/phase5_agent_tools.py` (worker → A2A `code.implement` + `tests.write` → Engineering Agent with scripted LLM and its real MCP client → gateway → sandbox) | ✅ module and tests written, `pip` + `pytest` exit 0 in the sandbox, token not echoed, 6 tool calls audited |
| Real GitHub run (`deploy/e2e/phase5_development.py`: branch → commit → PR → CI on `aiep-sandbox`) and `tests/integration/test_github_live.py` | **NOT RUN**: needs `GITHUB_TOKEN` |
| Real free-model runs (Phases 3–5) | **NOT RUN**: needs `OPENROUTER_API_KEY` |

### Phase 5 exit criterion
"One OpenProject task becomes a real PR with passing CI on the test repo, and every tool call is audited": **every link except the GitHub push/PR is verified live**. The GitHub steps are covered by unit tests against a real local git remote and a fake GitHub API. The live run is one command once the PAT is in `.env`.

### Next
1. Owner: create the fine-grained PAT (repo `aiep-sandbox`; Contents, Pull requests, Commit statuses, Webhooks: read/write; Actions, Checks, Metadata: read), put it in `.env` as `GITHUB_TOKEN`, then `docker compose ... up -d api worker mcp-gateway`, start the stub agents and run `python deploy/e2e/phase5_development.py .env`.
2. Owner: the OpenRouter key for the real-model runs.
3. ~~Merge~~: PR #5 merged 2026-12-18, CI green (backend, agents, mcp, sandbox, frontend, compose).
4. Phase 6 (QA, governance, observability) can start: rework loop on CI failure, Supervisor code review, the remaining approval types.

## 2026-12-19 — Phase 6: QA, governance, observability

**Branch:** `phase-6/qa-governance`. **Status:** built and unit/integration tested; stages 1–17 run end to end against fakes with human approvals. **Exit criterion met live on real GitHub (2026-12-19)**: `deploy/e2e/phase6_lifecycle.py` passed after the owner gave the token Contents: write. OpenTelemetry tracing moved to Phase 7.

### Delivered
- **Stages 12–14 (QA, rework):**
  - CI success passes; with no CI result, sandbox test evidence decides.
  - A failure creates a bug task under the task (synced to OpenProject as a Bug, closed on merge), then a `code.fix` round on the same PR (new commit).
  - After `REWORK_MAX_ATTEMPTS`, an `intervention` approval decides: try again, give directions, or stop.
- **Stage 15 (review and merge):**
  - Supervisor `code.review` reads the PR diff as data; it has no repo access. Its change requests loop back to `code.fix` at most twice.
  - High/critical security findings require a `security` approval (admin), then a human `code_review` approval.
  - The platform squash-merges, pinned to the approved head SHA. A merge conflict escalates to a person.
  - Stories and epics roll up to done.
- **Stages 16–17 (release and close):**
  - Supervisor `deliverable.validate` checks SRS coverage and writes release notes.
  - Then a `release` approval and a `deployment` approval (admin).
  - The run ends with a deployment document artifact and the project `completed`; nothing is deployed automatically.
- **Governance:** minimum role per approval type, `APPROVAL_TTL_HOURS` expiry (the run resumes with `expired`), Slack-compatible notifications from the audit log.
- **Observability:**
  - `/api/v1/metrics`: Prometheus format, platform metrics from PostgreSQL plus HTTP metrics; blocked at Traefik.
  - `/analytics/costs` and `/analytics/delivery`; Analytics page.
  - Development page with PRs across projects (`/pull-requests`).
- **UI:** the Approval Center shows the PR, CI, Supervisor findings and acceptance coverage, escalation reasons and the deliverable report; admin-only types are gated; the workflow panel shows stages 12–17.

### Test results
| Check | Result |
|---|---|
| Backend `pytest` | **~195 passed, 5 skipped**. New: `test_quality.py` (19): full lifecycle stages 1–17 with human approvals **and an audit-completeness check**, CI failure → bug → fix, rework limit → intervention, review loops (bounded), security approval needs an admin, human request changes, reject, merge conflict → escalate → retry, no auto-merge, release paths, deployment needs an admin, approval expiry, agents can't decide, halt + retry, metrics, analytics, notifications. Adapter tests for the permission probe and the Actions CI fallback |
| Agents `pytest` | **87 passed** (unit): code.fix, code.review (diff budget), deliverable.validate, golden prompts, truncation retry, MCP error unwrapping |
| Frontend vitest | **18 passed**; eslint, tsc, build pass |
| ruff / mypy --strict | pass |
| Live (stack): smoke OK; `/api/v1/metrics` 418 from outside, served inside with PostgreSQL data; analytics on real data; agents advertise the new skills; new worker jobs running | ✅ |
| Live: real free models (owner's OpenRouter key): smoke project ran `requirements.analyze` + `srs.generate` on `z-ai/glm-5.3:free` and waits for SRS approval | ✅ |
| Live: agents OpenRouter integration tests | 1 passed, 1 failed: **WorkPlan cut off at the output limit**; fixed (retry with a doubled budget, larger SRS/plan budgets). The re-run was stopped by the machine running low on memory, so **not re-verified yet** |
| Live: `tests/integration/test_github_live.py` with the owner's PAT | found the token lacked repository access (fixed by the owner except **Checks: read**); linking now probes real token access; CI falls back to the Actions API |
| Live: `deploy/e2e/phase6_lifecycle.py` (scripted agents, real GitHub, deliberate bug) | SRS → architecture → workspace → implement → tests ✅, **failed at the push: token lacks Contents: write**. The failure showed as "ExceptionGroup: agent error"; fixed so the real cause is reported |

| Live: **`deploy/e2e/phase6_lifecycle.py` on real GitHub** (scripted agents, deliberate bug on each task's first commit), project `01a28ab6-cf20-7a5e-9b53-5c4f1b11dee2` | ✅ **PHASE 6 LIFECYCLE OK**: stages 1–17 with 6 human approvals (srs, architecture, 2 code reviews, release, deployment). Both tasks: CI failed on the buggy commit → rework bug → code.fix → CI passed → Supervisor review → human approval → platform merged [aiep-sandbox#4](https://github.com/shashankss/aiep-sandbox/pull/4) and [#5](https://github.com/shashankss/aiep-sandbox/pull/5); both bugs closed; deployment document produced; project `completed`. CI read through the Actions fallback (token has no Checks: read) |
| Earlier live attempts | push refused while the token was read-only; one run stopped after one task (`DEV_MAX_TASKS_PER_RUN=1` left in the local `.env`); one run mixed real and scripted agents (Compose restarted the real agents as worker dependencies). In it the real Engineering Agent on a free model wrote a FastAPI version that CI could not install, and the platform correctly escalated after 3 fix rounds. Stub instructions now say to use `--no-deps` |

### Next
1. ~~Owner: give the token Contents: read and write~~ Done. Checks: read is still optional (Actions fallback). Then retry project `01a28a6a-ac49-726a-8a9f-d7632f3dccf8` ("Retry from last step"), or start the stub agents with `STUB_BUGGY_FIRST=1` and run `python deploy/e2e/phase6_lifecycle.py .env`.
2. Re-run the live agent tests (`pytest -m integration` in `agents/` with `OPENROUTER_TEST_API_KEY`).
3. ~~Merge~~: PR #6 merged 2026-12-19, CI green (backend, agents, mcp, sandbox, frontend, compose).

## 2026-12-19 — Phase 7: Production readiness

**Branch:** `phase-7/production`. **Status:** built and verified. Exit criteria: **restore drill passes** ✅ (live), **3 concurrent projects complete** ✅ (live on real GitHub + test), **security checklist signed off**: waiting for the owner (`docs/operations/security-checklist.md`).

### Delivered
- **Secrets:** every service reads Docker secret files (`/run/secrets/<setting>`); empty env vars fall back to them. `deploy/secrets/init.py` generates, imports (`--from-env`) and rotates them without printing values.
- **Production overlay** (`deploy/docker-compose.prod.yml`): HTTPS at Traefik (Let's Encrypt or the default certificate), HTTP→HTTPS, HSTS, production mode, all secrets as files, WAL archiving.
- **Hardening:** API security headers (CSP, frame deny, no-store, COOP/CORP, HSTS behind TLS); login throttling per email and per client IP; sandboxes can run under gVisor (`SANDBOX_RUNTIME=runsc`).
- **Dependency scanning:** CI `audit` jobs (pip-audit via OSV for every Python package, npm audit). Local run: no known vulnerabilities.
- **Single sign-on:** OpenID Connect (code flow + PKCE, JWKS-verified ID tokens, verified email, role from a mapped claim, default viewer); local logins keep working; migration 0006.
- **Tracing:** OpenTelemetry in api, worker, agents and gateway; trace context crosses HTTP calls.
- **Monitoring profile:** Prometheus (scrapes the internal metrics, 8 alert rules), Tempo, Grafana (provisioned datasources and an overview dashboard).
- **Backups:** `backup.py` (database incl. checkpoints + artifacts + manifest), `restore_drill.py` (throwaway restore with full checks), `restore.py` (guarded in-place restore).
- **Concurrency:** `AGENT_MAX_INFLIGHT` per-agent limit; a full agent makes steps wait in line (first come, first served across projects).
- **Ops docs:** `docs/operations/deployment.md`, `runbook.md`, `security-checklist.md`.

### Bugs found by the live runs (fixed, with tests)
- **Missed wake-up race:** an agent result recorded 6 ms before the run recorded its interrupt left a project waiting forever. Fix: row locks on the awaited task/PR, plus a recovery sweep.
- **GitHub merge race:** `405 "Base branch was modified"` when two projects merged at once. Fix: treated as retryable.
- **SSO:** new SSO users were briefly seen as inactive (the column default only applies at flush).

### Test results
| Check | Result |
|---|---|
| Backend `pytest` | **216 passed, 5 skipped**. New: hardening (throttling, headers, secret files), tracing, SSO (8, fake IdP with RS256), concurrency (3 projects at once with limit 1 complete; FIFO; missed wake-up repaired), merge race |
| Agents / MCP / sandbox `pytest` | 87 passed (2 skipped) / 60 passed (1 skipped) / 30 passed |
| Frontend vitest | **22 passed** (+4 SSO). eslint, tsc, build pass |
| ruff / mypy --strict | pass |
| Dependency audit (pip-audit OSV, npm audit) | no known vulnerabilities |
| Live: production overlay (TLS on 8443, secrets as files) | ✅ HTTPS 200, HTTP→HTTPS redirect, HSTS/CSP headers, internal paths 418, API in production mode with secrets read from files (env empty), login + UI over HTTPS, agents discovered with file-based tokens |
| Live: monitoring profile | ✅ Prometheus target up, 8 rules loaded (promtool OK); Tempo traces from api, worker, both agents; one trace spans worker → `POST /a2a` on the Supervisor → its model calls; Grafana healthy with the dashboard |
| Live: **restore drill** (`restore_drill.py` on a backup of this machine's data) | ✅ **RESTORE DRILL OK**: checksums, schema 0005, 3211 rows in 21 tables, 301 checkpoints, audit trigger, 79 artifacts with matching SHA-256 |
| Live: **three projects at once** (`phase7_concurrency.py`, scripted agents, real GitHub, `AGENT_MAX_INFLIGHT=2`) | ✅ **PHASE 7 CONCURRENCY OK**: 3/3 projects completed stages 1–17, 6/6 PRs merged on aiep-sandbox. The first attempt hit the merge race (fixed); the second exposed the wake-up race (fixed and deployed; the recovery sweep repaired the stuck project, which then completed). The in-flight sampling covered the final part of the run only (the watcher was restarted); the limit itself is covered by the unit test |

### Next
1. Owner: review and sign `docs/operations/security-checklist.md` (Phase 7 exit criterion).
2. Owner decisions still open: single team vs multi-tenant (decision 4), production host and domain for TLS.
3. ~~Re-run the live free-model agent tests~~ Done 2026-12-19: **2 passed** (5 min 39 s) on real free models after one more fix: an *empty* answer at the output limit (reasoning model spent the whole budget thinking) is now `OutputLimitReached`, not retried with the same budget; structured calls retry it with a doubled budget; analysis budget 2k→4k. Live usage: analysis 2,461 output tokens (above the old 2k budget), SRS 2,423 (10 FRs), work plan 9,982 (above the old 8k; 50 items), models `recursive/flint-v1.1:free` and `nvidia/nemotron-3-ultra-550b-a55b:free`.
4. ~~Merge~~: PR #7 merged 2026-12-19, CI green on all 11 jobs (incl. dependency audits).
5. Checklist follow-ups (2026-12-19, branch `chore/secret-scan-restore-test`):
   - **Secret scanning in CI:** gitleaks over the full git history on every PR; local run over 44 commits found only one test placeholder (allowlisted by value); verified it catches a fake GitHub token.
   - **Real in-place restore** (`deploy/e2e/phase7_restore.py` on the live dev stack): backup (5,761 rows) → drill OK → marker project created after the backup → `restore.py` → healthy in 24 s; same 22 projects, the marker gone, 16/16 sampled artifacts byte-identical through the API, row counts equal, login, approvals and the worker work: **PHASE 7 RESTORE OK**.

## 2026-12-19 — Phase 8: Jira Cloud replaces OpenProject
Branch `phase-8/jira`. Owner decisions: Jira **Cloud**; **replace** OpenProject; **one Jira project, a label per platform project** (see decisions.md).

### Delivered
- `app/integrations/jira/`:
  - `IssueTracker` port;
  - `JiraClient` (REST v3; ADF descriptions; issue types and create-screen fields discovered and cached; transitions; idempotent "Blocks" links with the id read back; enhanced JQL search with token pagination; 429/5xx retries with Retry-After);
  - vocabulary and hierarchy mapping.
- `app/services/jira_sync.py`:
  - push with intent row + `aiep-ref` marker (no duplicates on a lost response);
  - Epic / standard / Sub-task levels;
  - status by transition, with fallbacks;
  - unreachable status logged, not an error;
  - reconcile by label every minute;
  - import of issues people create with the label;
  - echo-safe inbound;
  - Epic moves in Jira update the platform parent.
- Webhooks: `POST /api/v1/webhooks/jira` (HMAC-SHA256 `X-Hub-Signature`, dedupe by `X-Atlassian-Webhook-Identifier`; the worker re-reads the issue).
- API/UI:
  - `jira` block on the project, with a link to the label search;
  - `POST /projects/{id}/jira/sync`;
  - issue keys linking to `/browse/KEY` on the task board.
- Migration **0007**: `jira_*` columns, enum values `jira`; old OpenProject links and webhook rows dropped; existing rows not auto-pushed.
- Removed: the `openproject` service and its volumes from Compose, `deploy/openproject/`, and the OpenProject e2e scripts. Secrets: `jira_api_token` and `jira_webhook_secret` in the production overlay.
- Added:
  - `deploy/jira/README.md` (setup);
  - `deploy/jira/check.py` (read-only check of the settings against the live project);
  - `deploy/e2e/jira_two_way.py` (live end-to-end);
  - `tests/integration/test_jira_live.py`.

  Docs updated: architecture, API, data model, operations. `schema-postgres.sql` regenerated through 0007; it had stopped at 0002.

### Test results (office machine)
| Check | Result |
|---|---|
| Backend `pytest tests/unit` | **224 passed** (incl. 2 reconcile-lock regression tests). New: `test_jira_client.py` (18, recorded-shape REST v3 responses), `test_jira_sync.py` (20, fake tracker that enforces Jira's hierarchy and transitions); webhook/API tests ported |
| Migrations (SQLite up/down + models match) | pass |
| PostgreSQL integration (`TEST_POSTGRES_URL`, throwaway postgres:16) | `test_postgres.py` 2 passed. `test_workflow_postgres.py` fails locally only because this Windows venv lacks libpq/psycopg-binary (environment, unchanged code path; runs in CI) |
| ruff / ruff format / mypy | pass |
| Frontend tsc / eslint / vitest | pass / pass / **22 passed** |
| Compose config (dev and prod overlay, `.env.example`) | pass |
| Live stack | backup taken first (`backups/20261219T031718Z`); migration 0006 → 0007 applied on PostgreSQL; api ready; worker runs `jira_*` jobs (idle while Jira is unconfigured); `/webhooks/jira` answers 503 without a secret; the old OpenProject container stopped (not removed; its volumes remain) |
| Live Jira: `check.py` | ✅ against `KAN` (team-managed Kanban; types Epic/Story/Task/Bug/Subtask; statuses To Do/In Progress/In Review/Done). `PROJ` was rejected: a Service Management project has no Epic type (check.py now fails on that) |
| Live Jira: `test_jira_live.py` | ✅ 1 passed: Epic → Story → Subtask, edit, transitions, idempotent link with the **Blocks direction confirmed**, label search, marker lookup, cleanup. Priority stays Medium because Priority is not on KAN's screens (skipped by design) |
| Live Jira: **`jira_two_way.py`** | ✅ **TWO-WAY SYNC OK**: 4 tasks pushed in 8 s as Epic > Story > Subtask (+ Task); dependency became "is blocked by"; platform status → Jira transition in 5 s; Jira edit (title + Done) → platform in 56 s; issue created in Jira imported under the epic in 59 s; 5 = 5, no duplicates |

### Bugs found by the live Jira run (fixed, with tests)
- **Reconcile never ran:** the push (every 5 s) and the reconcile (second 30) share the `jira_sync` lock and both fired at :30, so every reconcile was skipped. This was inherited from the OpenProject schedule, where webhooks hid it. Fix: reconcile at :32 and wait up to 20 s for the lock instead of skipping.
- **Jira search lags creates** by a few seconds. The e2e script now waits for it. The sync already tolerates the lag (2-minute create grace, 2-minute reconcile overlap).

### Next
1. ~~Owner: Jira site and token~~ Done: `JIRA_PROJECT_KEY=KAN`; all live checks pass (above).
2. Open the PR for `phase-8/jira`.
3. Optional cleanup on this machine: `docker rm aiep-openproject-1` and `docker volume rm aiep_opdata aiep_oppgdata` (old OpenProject data).
4. Production overlay: re-run `python deploy/secrets/init.py --from-env` to create `secrets/jira_api_token` (`secrets/openproject_api_key` is no longer used).


## 2026-12-19 — Fixes from the first real-model demo (PRs #11–#14)
| Check | Result |
|---|---|
| Backend `pytest` | **226 passed**, 5 skipped (new: a no-change task is done without a PR; a false no-change claim is refused) |
| Agents `pytest` | **94 passed**, 2 skipped (new: plans without tasks rejected; `pr.submit` no-change cases) |
| MCP `pytest` | **61 passed**, 1 skipped (`ahead` against a real git remote) |
| Sandbox `pytest` | **40 passed** (image pull: once under concurrency, failure reported, digest/tag parsing) |
| Frontend vitest / lint / tsc / build | **29 passed** / pass / pass / pass |
| ruff, format, mypy (CI scope) | pass |
| CI | 12/12 jobs green on #11, #12, #13 and #14 |
| Live sandbox image pull | `python:3.13-slim` pulled in 4 s, workspace started, Python 3.13.18 ran |
| Live FAQ run (free models) | plan 45 items (Nemotron Ultra); task 1 PR built the app (27 tests pass locally); task 2 → `task.no_change_needed`; task 3 PR opened |
| Smoke (`deploy/smoke.sh`) | OK after redeploy |
