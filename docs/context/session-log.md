# Session Log

The conversation history with Claude Code, newest session last. Each entry has the owner's request, what was done, and anything still open.
**Append a new entry at the end of every working session.** This file plus `decisions.md` and `docs/progress.md` is the full context needed to resume.

---

## Session 1 — 2026-12-18 (office machine, Windows 11)

### 1. Owner: pasted the master prompt (`master-prompt.md`)
- Claude inspected the environment: empty git repo on `main`, Python 3.14.7, Node 24.20, npm 11.19, git 2.53. **No Docker, no PostgreSQL, no Redis.**
- Claude wrote a Phase 0 plan for review (architecture docs, ERD, API contracts, draft Compose, AGENTS.md, open questions).

### 2. Owner: "Start the plan"
Phase 0 delivered:
- `docs/architecture/system-architecture.md`, `integration-design.md`, `data-model.md`, `api-contracts.md`
- `docs/implementation-plan.md`, `docs/progress.md`, `AGENTS.md`, `.env.example`, `.gitignore`, `README.md`, draft `deploy/docker-compose.yml`

Open questions raised (still open, see `decisions.md` → "Pending decisions"):
Docker host, GitHub App vs PAT, exact OpenRouter model slugs + budget, OpenProject bundled vs existing, auth model.

### 3. Owner: "commit it and start Phase 1"
- Git had no identity configured. The owner chose to use their account email (repo-local `user.name=shashankss.sonawane`). Before the first push to the public repo, the author email was switched to `shashankss@users.noreply.github.com` and the unpushed commits were rewritten.
- Phase 0 committed on `main` (`ae0bfb7`). Phase 1 work happens on branch `phase-1/foundation`.
- Auto mode **blocked** downloading portable PostgreSQL 16 binaries from get.enterprisedb.com. Claude switched to SQLite + fakeredis for local tests and put the real-PostgreSQL tests behind `TEST_POSTGRES_URL` (they run in CI).
- Phase 1 delivered (details in `docs/progress.md`): FastAPI backend (auth/RBAC, full ERD + Alembic, outbox → Redis Streams → SSE, project APIs, arq worker), React frontend shell (login, 7 modules, Portfolio + Project pages, live updates), Dockerfiles, Phase 1 Compose with profiles, CI, Makefile, smoke script.
- Results: backend 46 passed / 2 skipped (PG), ruff + mypy strict clean, frontend tests/lint/typecheck/build pass. **Not run:** Docker stack, PG integration tests.

### 4. Owner: "commit, and store all prompts and context so I can resume from home by pulling from the public repo"
- Added `CLAUDE.md` (auto-loaded by Claude Code) and `docs/context/` (this log, the master prompt, decisions, a resume guide).
- Committed Phase 1 + context on `phase-1/foundation`.
- Remote: `origin = https://github.com/shashankss/ai-engineering-platform.git` (public, was empty). Pushed `main` and `phase-1/foundation`.

### 5. Owner: "confirm I can resume from another laptop"
- Verified by an anonymous fresh clone of the public repo, a clean install, and the full backend + frontend test suites. All passed (same results as the working copy).

### 6. Owner: "use bundled OpenProject in our stack and start Phase 2"
- Branch `phase-2/openproject` (from `phase-1/foundation`). Phase 2 delivered. See `docs/progress.md` → Phase 2.
- Results: backend 87 passed / 3 skipped, frontend 3 passed, all lint/type/migration checks green.
- **Not verified live:** OpenProject round trip (no Docker). The assumptions to check are listed in progress.md.

### 7. Owner: "1" (run it live), "Docker is installed and running"
- Office machine now has Docker Desktop (per-user install; CLI at `%LOCALAPPDATA%\Programs\DockerDesktop\resources\bin`, not on PATH in Claude's shell). Port 80 is taken by a system process → `HTTP_PORT=8080`.
- Docker fixes: backend image installed a stub `app` package that shadowed `/app/app` (now installs deps only, plus `PYTHONPATH=/app`). The `minio/minio` image isn't pullable → moved to the `artifacts` profile (S3 store choice deferred to Phase 3).
- Added `deploy/openproject/bootstrap.sh` (fully automated OpenProject setup) and `deploy/e2e/openproject_{two_way,outage}.py` (live checks).
- Live run found 6 bugs. All fixed with regression tests (see progress.md → Phase 2 → "Bugs found by the live run").
- **Everything verified live**: smoke, PG tests and alembic on real PG, live OpenProject test, two-way sync, forced-retry outage. Backend 95 passed / 3 skipped.

### 8. Owner: "open the PRs", then "merge both PRs"
- PR #1 (`phase-1/foundation` → `main`) and PR #2 (`phase-2/openproject`, stacked) were created via the GitHub REST API. The `gh` CLI isn't installed; the token comes from Git Credential Manager (`git credential fill`) and is never printed.
- CI was green on both PRs. Both were merged with merge commits (`bb767ba`, `fdd12a0`). CI on `main` is green.
- `main` now contains Phases 0–2. The phase branches remain on origin and can be deleted.
- Started `phase-3/supervisor` from `main` (only this log entry so far).

### 9. Owner: "delete the old phase branches", then "use free models"
- Deleted the merged `phase-1/foundation` and `phase-2/openproject` branches (origin and local).
- Free models: OpenRouter has no free OpenAI or Claude models. Chose GLM 5.3 (Supervisor) and Nemotron 3 Ultra (engineering), with fallbacks. See decisions.md.
- Built Phase 3 step 1 (LLM gateway + budget/cost accounting): 116 passed. Live OpenRouter test waits on the owner's key.

### (Superseded) Where to pick up next (Phase 3)
1. If `OPENROUTER_API_KEY` is in `.env`: `cd backend && OPENROUTER_TEST_API_KEY=<key> .venv/Scripts/python -m pytest -m integration -k openrouter -s`.
2. Continue Phase 3 steps 2–5 (implementation-plan.md).

### (Superseded) Where to pick up next (after the Phase 2 live run)
1. On a new machine: `cp .env.example .env` (fill in secrets), `docker compose -f deploy/docker-compose.yml --env-file .env up -d`, wait for OpenProject to be healthy (~3–5 min on first start), then run `bash deploy/openproject/bootstrap.sh`. The two `deploy/e2e` scripts re-verify sync.
2. ~~Open and merge the Phase 1/2 PRs~~: done (#1, #2).
3. Answer the model slugs/budget question, then start **Phase 3: OpenRouter + Supervisor agent** on branch `phase-3/supervisor`.

### (Superseded) Where to pick up next after Phase 2 code
1. With Docker: `make up` → `deploy/openproject/README.md` setup → `pytest -m integration -k openproject` → manual two-way check in the UI.

### (Superseded) Where to pick up next after Phase 1
1. On a machine with Docker: `cp .env.example .env` (set secrets), `make up`, `make smoke`, then run the PG integration tests (see README).
2. Open a PR `phase-1/foundation → main` and let CI (with PostgreSQL) go green. Merge.
3. Answer the pending decisions, then start **Phase 2: OpenProject integration**.

---

## Session 2 — 2026-12-18 (home machine, Windows 11)

### 1. Owner: "Resume from the office laptop" (read context, check environment, set up, run tests, create .env, start the stack, continue Phase 3 on free models)
- Environment:
  - Python 3.14.7 via `py` (no `python` on PATH), Node 24.14 / npm 11.9.
  - Docker Desktop 29.2.1 (CLI on PATH; the daemon was started by Claude). Ports 80/8080/8081 were free; `HTTP_PORT=8080` kept.
- **Smart App Control is on** and blocks freshly downloaded unsigned native modules. Workarounds that leave the policy alone:
  - pure-Python SQLAlchemy (`--no-binary sqlalchemy`, `DISABLE_SQLALCHEMY_CEXT=1`);
  - the pure mypy wheel;
  - rolldown's WASI binding (`npm i --no-save --force @rolldown/binding-wasm32-wasi@<rolldown version>`, then `NAPI_RS_FORCE_WASI=1` for vitest/vite);
  - psycopg/libpq tests in a Linux container. Details in decisions.md.
- Checkout healthy (backend 116/4, frontend 3). `.env` created with fresh secrets (not printed); `OPENROUTER_API_KEY` left empty.
- Stack up; OpenProject healthy in ~90 s; `bootstrap.sh` (needs `python` on PATH: prefix `PATH="$PWD/backend/.venv/Scripts:$PATH"`), smoke, two-way e2e and the live OpenProject test all passed.
- No OpenRouter key in `.env`, so the live OpenRouter test was not run.

### 2. Phase 3 steps 2–5 (branch `phase-3/supervisor`, commit `d746197`, pushed)
- New `contracts/` and `agents/` packages; the OpenRouter gateway moved to agents.
- A2A server/client, Supervisor skills with versioned prompts, LangGraph lifecycle v1 with the PostgreSQL checkpointer.
- Approvals, agents, executions and artifacts APIs; Approval Center, Agent Control Center v1, SRS/plan viewers.
- Live-verified with a scripted-LLM Supervisor, including a worker restart while waiting for approval. Details: progress.md → Phase 3.

### 3. Owner (mid-session): "Run the next phase once this one is completed, don't wait for my approval"
- Phase 4 built on stacked branch `phase-4/engineering`:
  - async A2A (push callbacks, reconciler, circuit breaker);
  - Engineering Agent;
  - Supervisor `architecture.validate`;
  - graph stages 5–7;
  - architecture viewer and Execution History UI.
- Live-verified with scripted-LLM agents, including a **worker restart while the Engineering Agent was working**. Details: progress.md → Phase 4.
- Not done: no PRs were opened (not requested). Both branches are pushed: `phase-3/supervisor` → `phase-4/engineering` (stacked).

### (Superseded by the Phase 5 entry below) Where to pick up next
1. **Owner**: put the free OpenRouter key in `.env` (`OPENROUTER_API_KEY`), enable free endpoints at openrouter.ai/settings/privacy, then `docker compose -f deploy/docker-compose.yml --env-file .env up -d supervisor-agent engineering-agent` and run:
   - `cd agents && OPENROUTER_TEST_API_KEY=<key> .venv/Scripts/python -m pytest -m integration -s`
   - `python deploy/e2e/phase3_lifecycle.py .env` and `python deploy/e2e/phase4_architecture.py .env` (real agents; free models can take minutes per call).
2. ~~Decide on PRs~~ Done: PRs #3 and #4 merged into `main` (see the Update below).
3. **Phase 5 is blocked on the GitHub decision** (decisions.md → Pending #2): GitHub App or fine-grained PAT, which account/org, and a dedicated test repo.
4. On a new machine: `pip install -e ../contracts -e ".[dev]"` in both `backend/` and `agents/` venvs. With Smart App Control on, see the workarounds above.

### Update (same session): PRs #3 (Phase 3) and #4 (Phase 4) merged into `main`
- The first CI run failed `backend` lint on both PRs: ruff PT018 in `test_workflow_postgres.py` (Phase 3), and E501 in `test_a2a_storage_registry.py` (Phase 4). The E501 was a real miss on Phase 4. My earlier "lint clean" for Phase 4 was wrong.
- Fixed with `5b2878b` and `ae784c1`. CI was then all green, including the backend PostgreSQL integration tests. PR #4 was retargeted to `main` after #3 merged.
- `main` is now `daae854`. Start Phase 5 from `main` on `phase-5/<name>` once the GitHub decision is made.

### 4. Owner: branches deleted; "use a fine-grained PAT on my account for Phase 5"; "go"
- Deleted `phase-3/supervisor` and `phase-4/engineering` (fully merged). Recorded the GitHub decision. Created the private test repo **`shashankss/aiep-sandbox`** (README + pytest CI, green) with the owner's gh login.
- Built Phase 5 on `phase-5/github`:
  - `sandbox/`: runner + egress proxy;
  - `mcp/`: MCP gateway, policy gate, fail-closed audit, git with a separate git dir;
  - agent skills `code.implement`, `tests.write`, `pr.submit` over MCP;
  - platform: GitHub adapter, webhooks, CI poller, tool audit API, workflow stages 8–11;
  - Development UI; CI jobs.
- Generated new local secrets in `.env` (never printed): `MCP_TOKEN_SECRET`, `MCP_ADMIN_TOKEN`, `SANDBOX_RUNNER_TOKEN`, `TOOL_AUDIT_TOKEN`, plus `GITHUB_DEFAULT_REPO=shashankss/aiep-sandbox`. **`GITHUB_TOKEN` is empty** (owner creates the PAT).
- Live-verified: sandbox escape checks (18/18), MCP tool chain with audit in PostgreSQL, the Engineering Agent's real MCP client over A2A. A real bug was found and fixed by the live run (audit URL trailing slash → 307 → every call refused, i.e. fail-closed worked). Results: progress.md → Phase 5.

### Where to pick up next
1. **Owner — GitHub PAT**: github.com → Settings → Developer settings → Fine-grained tokens. Owner `shashankss`, only `aiep-sandbox`.
   - Permissions: Contents, Pull requests, Commit statuses, Webhooks: read/write; Actions, Checks, Metadata: read.
   - Put it in `.env` as `GITHUB_TOKEN=…` (never in chat or commits), then `docker compose -f deploy/docker-compose.yml --env-file .env up -d api worker mcp-gateway`.
   - Start the stub agents (`deploy/e2e/stub_agents.py` docstring; the engineering stub also joins `aiep_tools`) and run `python deploy/e2e/phase5_development.py .env`. This is the Phase 5 exit criterion: a real PR with passing CI.
   - Also run `GITHUB_TEST_REPO=shashankss/aiep-sandbox pytest -m integration tests/integration/test_github_live.py` in `backend/`.
2. **Owner — OpenRouter key** for the real free-model runs (Phases 3–5); commands in the Phase 3/4 notes above.
3. ~~Open a PR for `phase-5/github`~~ Done: PR #5 merged into `main` (CI green on all six jobs); branch deleted.
4. Phase 6 (QA, governance, observability): rework loop on CI failure (tasks are left `blocked` today), Supervisor `code.review`, remaining approval types, OpenTelemetry/Prometheus.
5. New machine: also create venvs for `mcp/` and `sandbox/` (`py -m venv .venv` + `pip install -e ../contracts -e ".[dev]"`; sandbox needs no contracts).

## Session 2, continued — 2026-12-19: Phase 5 merged, Phase 6 built
- PR #5 merged; Phase 6 built on `phase-6/qa-governance` (see progress.md → Phase 6).
- The owner added `OPENROUTER_API_KEY` and `GITHUB_TOKEN` to `.env` (values never printed). The first live runs found three real problems, all fixed in code:
  - a work plan cut off at the model's output limit;
  - fine-grained token permissions not detected by the repo `permissions` field;
  - MCP errors hidden inside an `ExceptionGroup`.
- **Blocking:** the token lacks **Contents: write** (push refused, 403) and **Checks: read** (worked around via Actions).
- The real agent containers are running again (the stubs are stopped).

- 2026-12-19: owner fixed the token; **Phase 6 live check passed on real GitHub** (stages 1–17, rework loop, merges #4/#5 on aiep-sandbox, project completed). PR #3 on aiep-sandbox is left open from a mixed run (blocked task).

### Where to pick up next
1. ~~Owner: token permissions~~ Done (Checks: read optional). Then retry project `01a28a6a-…` or run `deploy/e2e/phase6_lifecycle.py` with the stub agents (`STUB_BUGGY_FIRST=1`, see `stub_agents.py`).
2. Re-run the agents' live OpenRouter tests (the last run was stopped for low memory).
3. ~~Open a PR for `phase-6/qa-governance`~~ Done: PR #6 merged into `main` (CI green on all six jobs); branch deleted.
4. Phase 7: production readiness, including OpenTelemetry tracing.

## Session 2, continued — 2026-12-19: Phase 6 merged, Phase 7 built
- PR #6 merged. Phase 7 on `phase-7/production`: secrets as files, production TLS overlay, security headers, login throttling, gVisor option, dependency audits, OIDC SSO, OpenTelemetry + monitoring profile, backups with a restore drill, per-agent concurrency, operations docs. Details and results: progress.md → Phase 7.
- Live: production overlay over HTTPS; restore drill OK; three projects at once completed on real GitHub (after fixing a merge race and a missed-wake-up race found by the run).
- Local `.env` changes (values never printed): `DEV_MAX_TASKS_PER_RUN=0`, `AGENT_MAX_INFLIGHT=2`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://tempo:4318`, `GRAFANA_ADMIN_PASSWORD`. `secrets/` generated from `.env` (git-ignored).
- This machine: a WSL process holds `[::1]:8080`, so `localhost:8080` can hit it; scripts use `127.0.0.1:8080`.

### Where to pick up next
1. **Owner:** sign `docs/operations/security-checklist.md`; decide single team vs multi-tenant; choose the production host/domain.
2. ~~Open a PR for `phase-7/production`~~ Done: PR #7 merged into `main` (CI green on all 11 jobs; the first run caught a missing `pyjwt[crypto]` dependency, fixed); branch deleted.
3. ~~Re-run the live free-model agent tests~~ Done: 2 passed after the empty-answer fix (branch `fix/llm-output-limit`).

## Session 2, wrap-up — 2026-12-19
- PR #7 (Phase 7) and PR #8 (`fix/llm-output-limit`) merged into `main`; all phase and fix branches deleted. `main` is the only branch.
- Live free-model agent tests: **2 passed** on real OpenRouter free models after the empty-answer fix (details: progress.md → Phase 7).
- `shashankss/aiep-sandbox`: PR #3 (left over from the mixed real/scripted agent run) closed without merging and its branch deleted. PRs #1, #2, #4, #5 were merged by the platform's own live checks.
- Running on this machine: the dev stack with the real agents; tracing on (`OTEL_EXPORTER_OTLP_ENDPOINT=http://tempo:4318`) and the monitoring profile (Prometheus, Tempo, Grafana on 127.0.0.1:3000). Use `http://127.0.0.1:8080`: a WSL process holds `[::1]:8080`.

### Where to pick up next
1. **Owner:** review and sign `docs/operations/security-checklist.md` (the last Phase 7 exit criterion).
2. **Owner decisions:** single team vs multi-tenant (decisions.md → Pending 4); the production host and domain for TLS (`PUBLIC_HOST`, `ACME_EMAIL`).
3. Optional: add **Checks: read** to the GitHub token (CI is read from the Actions API without it).
4. On a new machine: venvs for `backend/`, `agents/`, `mcp/`, `sandbox/` (`pip install -e ../contracts -e ".[dev]"`; sandbox without contracts); `secrets/` only for the production overlay (`python deploy/secrets/init.py`).
- Checklist follow-ups: gitleaks secret scanning added to CI (history clean); a real in-place restore on the live dev stack passed (`deploy/e2e/phase7_restore.py`). The live database now is the restore of backup 20261218T214710Z (identical data).

## Session 3 — 2026-12-19: Jira replaces OpenProject (Phase 8)
- Owner: "Use JIRA instead of OpenProject". Decisions:
  - Jira Cloud;
  - replace OpenProject, don't keep both;
  - one Jira project with a **label per platform project**. The owner first chose an Epic per project, then labels once told that plans are 3 levels deep.
- Built on `phase-8/jira`: Jira client, sync, webhooks, migration 0007, API/UI, deploy and docs. Details and test results: progress.md → Phase 8.
- On this machine:
  - Docker Desktop was not running; started it, and the stack came back.
  - Backup `backups/20261219T031718Z` taken, then 0007 applied to the live DB.
  - The `openproject` container is stopped (not removed).
  - Local `.env`: the `OPENPROJECT_*` lines were replaced by empty `JIRA_*` placeholders (no values printed).
  - Note: the live database held only 6 rows (0 projects) *before* this session's changes.
- **Not yet verified live against Jira**: it needs the owner's site and token.

### Where to pick up next
1. **Owner:** Jira site + project + classic API token → `.env` (`deploy/jira/README.md`, decisions.md → Pending 6).
2. Run `deploy/jira/check.py`, `test_jira_live.py` (checks the link direction), and `deploy/e2e/jira_two_way.py`. Record the results in progress.md, then open the PR for `phase-8/jira`.
3. Still open from before: sign `docs/operations/security-checklist.md`; tenancy (Pending 4); production host/domain.
- Owner added the Jira settings to `.env`. `check.py` rejected `PROJ` (Service Management, no Epic type). With the owner's OK, switched to `JIRA_PROJECT_KEY=KAN` (team-managed Kanban).
- Live results:
  - `check.py` OK;
  - `test_jira_live.py` passed (Blocks direction confirmed);
  - **`jira_two_way.py`: TWO-WAY SYNC OK**.
- The live run found a real bug: the reconcile always lost the lock to the push, because both ran at :30. Fixed, with tests.
- Demo data left in KAN on purpose: three `aiep-two-way-demo-*` labels (two from runs that failed partway, before the fixes). Delete them in Jira if not wanted.

### Where to pick up next (supersedes the list above)
1. Open the PR for `phase-8/jira` and merge once CI is green.
2. Still open from before: sign `docs/operations/security-checklist.md`; tenancy (Pending 4); production host/domain (then the optional Jira webhook).

### Wrap-up: PR #10 merged
- PR #10 (Phase 8, Jira) merged into `main` with all 12 CI jobs green. `phase-8/jira` deleted; `main` is the only branch.
- **Office laptop, to resume:**
  - `git pull`.
  - Add the Jira settings to that machine's `.env`: `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_PROJECT_KEY=KAN`. `.env` is not in git; copy the token by hand, never through chat or commits.
  - `docker compose -f deploy/docker-compose.yml --env-file .env up -d --build`. This applies migration 0007; take a backup first with `python deploy/backup/backup.py`.
  - Then `python deploy/jira/check.py .env`. The old `openproject` container there can be stopped or removed.
- Next: sign `docs/operations/security-checklist.md`; tenancy (Pending 4); production host/domain.

## Session 4 — 2026-12-19: office machine resumed on Phase 8
- Owner: "pull the latest code and help me with the next steps". `main` fast-forwarded 52 commits (to `878add8`); the stale local `phase-3/supervisor` branch was deleted (already in `main`).
- The office `.env` was still at Phase 2. Claude merged it with `.env.example`; the owner then replaced it with their own `.env` (home-style, with Jira, OpenRouter and GitHub values) and set `JIRA_PROJECT_KEY=KAN`. Old office `.env` kept outside the repo at `~/aiep-env-backups/office.env.bak-2026-12-19`.
- The old office database (Phase 2 schema, 11 projects) did not match the new `.env` passwords. The owner chose a **fresh database**: the `aiep_pgdata` volume was removed after a `pg_dump` to `backups/office-pre-phase8-20261219/platform.dump` (git-ignored). `deploy/backup/backup.py` cannot back up a pre-0003 schema (it counts tables that do not exist yet).
- Created venvs for `agents/`, `mcp/`, `sandbox/`; added `contracts` to the `backend/` venv.
- Results on this machine:
  - full dev stack up, all containers healthy, DB at 0007; `deploy/smoke.sh` OK (run it with `BASE_URL=http://127.0.0.1:8080`: the script reads `BASE_URL`, and `localhost:80` is another service here);
  - `deploy/jira/check.py .env`: RESULT OK (KAN, team-managed);
  - unit tests: backend 224 passed / 5 skipped, agents 89 / 2, mcp 60 / 1, sandbox 30.
- Note: a `bash -x` trace of `smoke.sh` printed local `.env` secrets into the session transcript (not sent anywhere). Rotate `JWT_SECRET`, `PLATFORM_ENCRYPTION_KEY`, `BOOTSTRAP_ADMIN_PASSWORD`, `POSTGRES_PASSWORD` and the S3 keys if that matters. Never trace scripts that source `.env`.
- Left in place: the unused `openproject/openproject:15` image and the `aiep_opdata` / `aiep_oppgdata` volumes.

### Where to pick up next
1. Optional on this machine: `deploy/e2e/jira_two_way.py` (creates demo issues in KAN) and the live agent tests with the OpenRouter key.
2. Still open: sign `docs/operations/security-checklist.md`; tenancy (Pending 4); production host/domain.


## Session 4, continued — 2026-12-19: demo, workflow panel, and three platform fixes
Owner tried the platform with **real free models**, clicking through the UI. This found four problems, all fixed and merged (PRs #11–#14):

- **#11 Workflow panel** (`frontend/src/components/WorkflowPanel.tsx`): the lifecycle is shown as six phases of steps (Requirements, Planning, Design, Development "repeats for each task", Quality and review, Release). Each step shows who does it, what it does, the time taken and the number of tries. A "Now" box shows the agent, skill, model, model calls and tool calls, plus a link to any approval waiting. nginx now sends `index.html` with `Cache-Control: no-cache`, so a new UI shows up on a normal reload; hashed assets stay cached for a year.
- **#12 The plan must contain tasks:** the "ChatBot to interact with Transaction PDF" project produced an epics-only plan, which went through development with no code. `WorkPlan` now rejects a plan without tasks; the model gets the error and repairs it. Also fixed the `system-architecture.md` class diagram, which GitHub's Mermaid could not render.
- **#13 The sandbox runner pulls a missing image:** container create does not pull, so a host without `python:3.12-slim` failed every development step. The image is now pulled once, under a lock.
- **#14 A task that needs no code change is done:** on the **FAQ Chatbot** project, task 1's PR built the whole app; task 2 changed nothing, and GitHub refused the empty PR (422). `git_commit` now reports `ahead`, `pr.submit` returns `no_changes`, and the platform checks it with GitHub's compare API. The task becomes done with a `task.no_change_needed` event, and the run goes on to the next task. Verified live: the retried run closed task 2 this way, then implemented task 3 and opened its PR.
- **Free model fallback:** `openrouter/free` routes to tiny models (e.g. a 1.7B model) that fail large structured outputs. The office `.env` now has `SUPERVISOR_FALLBACK_MODELS=google/gemma-4-31b-it:free,nvidia/nemotron-3-ultra-550b-a55b:free`; Nemotron Ultra produced the FAQ plan (45 items). Do the same on the home `.env`.
- **The platform does not host the app.** Agents push code to `shashankss/aiep-sandbox` (private); run it from a clone. The FAQ bot from task 1 (aiep-sandbox `main`, `9982c59`) was checked locally: 27 tests pass, and the page and answers work. One gap: "I lost my debit card" gets the fallback answer, because `_match_topic` matches exact phrases only. Not yet raised as a task.
- Test results at the end: backend 226 passed / 5 skipped, agents 94 / 2, mcp 61 / 1, sandbox 40, frontend 29; CI green (12 jobs) on #11–#14. The live stack runs `main` as of `a79ddd3`.

### Where to pick up next
1. **FAQ Chatbot run** (project `01a28d14-…`): waiting for the second PR's CI on aiep-sandbox, then the agent's code review, then **your code approval** in the UI. 41 tasks remain, so expect more approvals.
2. Optional: a task for word-based keyword matching in the FAQ bot ("I lost my debit card").
3. Cleanup: the "Smoke test" projects and the "ChatBot to interact with Transaction PDF" project are in failed or odd states. The old OpenProject image and the `aiep_opdata` / `aiep_oppgdata` volumes are still unused.
4. Still open: sign `docs/operations/security-checklist.md`; tenancy (Pending 4); production host/domain.
