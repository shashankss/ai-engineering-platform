# Implementation Plan

Each phase ends with: tests run → results logged in `docs/progress.md` → next action recommended → wait for approval if the phase changes scope.
"Done" means automated tests pass. For integrations, it also means a real integration test was run against the live service, or the doc states explicitly that it is **untested pending credentials**.

## Phase 0 — Architecture and contracts ✅ (this milestone)
- System architecture, integration design, data model (ERD), API and event contracts, AGENTS.md, `.env.example`, draft `deploy/docker-compose.yml`.
- Exit: approval of this plan by the project owner.

## Phase 1 — Foundation 🟡 (code complete; Compose run pending Docker)
1. Monorepo scaffold: `backend/` (uv, Python 3.12, ruff, mypy --strict, pytest), `frontend/` (Vite React TS, eslint, vitest), `agents/`, `mcp/`, `sandbox/`, `deploy/`. Pre-commit. GitHub Actions CI (lint, type, test).
2. Backend core: settings (pydantic-settings), structlog with secret redaction, problem+json errors, health endpoints, DB session (async SQLAlchemy + asyncpg), Alembic initial migration for the full ERD.
3. Auth: local users + JWT, RBAC dependency, seed admin from env. Service tokens for agents.
4. Event backbone: `audit_events` outbox writer, relay job, Redis Stream, SSE endpoint.
5. Frontend shell: layout, routing for 7 modules, API client (generated from OpenAPI), auth, SSE hook. Portfolio page reading `/projects`.
6. Compose: postgres, redis, minio, api, worker, frontend, traefik. `make up` / `make test`.
- **Tests:** unit (config, redaction, RBAC, outbox), DB integration (testcontainers or Compose Postgres), migration up/down, API contract tests.
- **Exit:** `docker compose up` gives a healthy stack, login works, and creating an empty project emits an SSE event.

## Phase 2 — OpenProject integration ✅ (superseded by Phase 8: Jira Cloud replaced OpenProject on 2026-12-19)
1. `ProjectTracker` port + `OpenProjectClient` (HAL parsing, lockVersion retries, type/status discovery, status map config).
2. Outbox-driven sync worker with an idempotency log. Inbound webhook with HMAC. Reconciler.
3. OpenProject service in Compose (bot user + API key bootstrap documented).
4. UI: Project Workspace (task tree, dependencies, status), Portfolio health.
- **Tests:** unit with recorded HAL fixtures. **Real integration test** against the Compose OpenProject: create project → work packages → relation → status update → webhook round-trip.
- **Exit:** a manually created plan syncs both ways without duplicates after a forced retry.

## Phase 3 — OpenRouter + Supervisor Agent ✅ (live-verified with a scripted LLM; real free-model run pending the owner's key)
1. `LLMGateway` + `OpenRouterGateway` (retries, fallback models, structured output, usage/cost capture, budget guard).
2. Agent framework `agents/common`: `BaseAgent`, A2A server wrapper, Agent Card, execution recording.
3. Supervisor skills: `requirements.analyze`, `srs.generate`, `plan.decompose`, with versioned prompts in `agents/supervisor/prompts/`.
4. LangGraph lifecycle graph v1 (stages 1–4) with the Postgres checkpointer. Optional SRS approval interrupt.
5. UI: requirement submission, SRS viewer, plan preview, Approval Center (SRS type), Agent Control Center v1.
- **Tests:** gateway unit tests with mocked HTTP. Golden-file tests of prompt rendering. Graph tests with a fake LLM. **Real OpenRouter smoke test** (cheap model, gated by `OPENROUTER_API_KEY`). E2E: requirement → SRS → OpenProject tasks.
- **Exit:** a real requirement produces an SRS artifact and a work-package tree in OpenProject, and the costs are recorded.

## Phase 4 — A2A + Claude Engineering Agent ✅ (live-verified with scripted LLMs; real free-model run pending the owner's key)
1. `AgentClient` port + A2A HTTP client (send, stream, get, cancel, push config). Callback endpoint. A2A reconciler.
2. Engineering agent service: Agent Card, skills `architecture.design`, `schema.design`, `api.design`.
3. Graph stages 5–7: delegate architecture, Supervisor validation loop (bounded), architecture approval.
4. Agent registry discovery. Circuit breakers. Execution History UI (messages, artifacts, durations, costs).
- **Tests:** A2A contract tests against the SDK's reference client/server. Agent unit tests with a fake LLM. Integration test: two real agent containers + orchestrator, with a stubbed LLM, then one run with real models.
- **Exit:** architecture docs are produced by Claude, validated by the Supervisor and approved in the UI, and the workflow survives a worker restart mid-task.

## Phase 5 — GitHub + MCP + sandboxes
_Status (2026-12-18): built on `phase-5/github`; tool chain and sandbox isolation verified live; the real GitHub run waits for the owner's PAT. See docs/progress.md._
1. GitHub App client (installation tokens, branches, PRs, checks). Webhook intake + processors. Repo linking UI.
2. Sandbox runner: rootless container per workspace, limits, egress allow-list, TTL cleanup.
3. MCP servers: fs, terminal, github, with the policy gate and `tool_invocations` recording.
4. Engineering skills `code.implement`, `tests.write`, `pr.submit`. Graph stages 8–11.
5. Development Workspace UI (branches, commits, PRs, CI status).
- **Tests:** policy-gate unit tests (path traversal, denied commands, protected branch push). Sandbox escape checks (no socket, no host FS, blocked egress). **Real GitHub test** on a dedicated test repo: branch → commit → PR → check webhook.
- **Exit:** one OpenProject task becomes a real PR with passing CI on the test repo, and every tool call is audited.

## Phase 6 — QA, governance, observability
_Status (2026-12-18): built on `phase-6/qa-governance`; OpenTelemetry tracing moved to Phase 7 (with the collector and Grafana). See docs/progress.md._
1. QA gate: CI results + sandbox test runs → `test_runs`. Failures create `rework` tasks (OpenProject bugs) → `code.fix` loop (bounded) → escalation.
2. Supervisor `code.review` / `deliverable.validate` with acceptance-criteria coverage.
3. Full approval types (code review, security, release, deployment, intervention), expiry and notifications.
4. OpenTelemetry tracing, Prometheus metrics, Analytics module.
- **Tests:** rework loop E2E with a deliberately failing test. Approval authorization tests (agents can't approve, requester can't self-approve). Audit completeness test (every state transition has an event).
- **Exit:** the full lifecycle (stages 1–17) runs on a small sample requirement with human approvals.

## Phase 7 — Production readiness
_Status (2026-12-19): built on `phase-7/production`; restore drill and 3 concurrent projects verified live; security checklist awaits the owner's sign-off. See docs/progress.md._
- Secret management (Docker secrets / Vault option), TLS, OIDC SSO, security headers, dependency scanning, gVisor option for sandboxes.
- Backup/restore (pg_dump + WAL archiving, MinIO replication), tested restore runbook.
- Multi-project concurrency test (N parallel projects, per-agent concurrency limits, fair queueing).
- Monitoring stack (Prometheus, Grafana, Loki/Tempo), alerts.
- Deployment and operations docs. Hardening review.
- **Exit:** restore drill passes, 3 concurrent projects complete, and the security checklist is signed off.

## Phase 8 — Jira Cloud replaces OpenProject
_Status (2026-12-19): built on `phase-8/jira`; unit/migration tests pass and the stack runs it; the live Jira check waits for the owner's Jira site and token. See docs/progress.md._
- `IssueTracker` port + `JiraClient` (REST v3, ADF, transitions, issue links, enhanced JQL search, retries).
- `JiraSync`: one Jira project, a label per platform project, hierarchy mapped onto Epic / standard / Sub-task, duplicate-safe creates, transitions with fallbacks, reconcile every minute, optional signed webhooks.
- Migration 0007 (columns, enum values), API/UI renamed (`jira` block, `/jira/sync`, `/webhooks/jira`, issue keys on the board), OpenProject container and scripts removed.
- `deploy/jira/README.md` (setup), `deploy/jira/check.py` (read-only config check), `deploy/e2e/jira_two_way.py`, `tests/integration/test_jira_live.py`.
- **Exit:** `jira_two_way.py` passes against the owner's Jira project (hierarchy, labels, link, transitions both ways, import, no duplicates).

## Initial implementation tasks (Phase 1 backlog)
1. `chore`: repo scaffold, tooling, pre-commit, CI workflow.
2. `feat(backend)`: settings, logging + redaction, errors, health.
3. `feat(db)`: SQLAlchemy models + Alembic migration for the ERD, plus the append-only trigger for `audit_events`.
4. `feat(auth)`: users, JWT, RBAC, service tokens.
5. `feat(events)`: outbox, relay, Redis Streams, SSE.
6. `feat(frontend)`: shell, routing, auth, Portfolio page.
7. `chore(deploy)`: Compose for the core services, Makefile, smoke test script.
8. `docs`: progress update, OpenAPI export.

## Open decisions needed from the owner
1. **Docker host:** install Docker Desktop (WSL2) on this machine, or use a remote Linux host?
2. **GitHub:** GitHub App (recommended) or fine-grained PAT. Org or user account. A dedicated test repo.
3. **Models:** exact OpenRouter slugs for the Supervisor (OpenAI) and the Engineering Agent (Claude), and a monthly budget.
4. **OpenProject:** run it in our Compose stack (recommended to start with) or use an existing instance?
5. **Auth:** local accounts to start, OIDC later? Single team or multi-tenant?
