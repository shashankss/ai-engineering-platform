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

### Where to pick up next (Phase 3)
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
