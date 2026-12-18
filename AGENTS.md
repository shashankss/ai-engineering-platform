# AGENTS.md — Working Agreement for Humans and AI Contributors

Read this before changing anything in this repository.

## Source of truth
- Architecture: `docs/architecture/*.md`. Plan: `docs/implementation-plan.md`. Status: `docs/progress.md`.
- If code and docs disagree, fix one of them in the same change. Don't let them drift.

## Repository layout (target)
```
backend/            FastAPI app, domain, persistence, integrations, workflows (LangGraph), workers
  app/api/          HTTP routers only: validation + call into services
  app/domain/       Pydantic models, enums, pure business rules (no I/O)
  app/services/     Use cases. Orchestrate repos + ports. Emit audit events
  app/persistence/  SQLAlchemy models, repositories, Alembic migrations
  app/integrations/ Ports (Protocols) + adapters: llm, openproject, github, a2a, tools, storage
  app/workflows/    LangGraph graphs, nodes, interrupts
  app/workers/      arq job entrypoints
  app/events/       Event envelope, schemas, outbox, relay
contracts/          aiep_contracts: shared wire contracts (A2A subset, skill payloads, SRS/WorkPlan). Pure Pydantic
agents/aiep_agents/common/      BaseAgent, A2A server wrapper, Agent Card, LLM gateway (OpenRouter), metering, prompts
agents/aiep_agents/supervisor/  Supervisor agent (prompts/<skill>/<version>.md, golden-file tested)
agents/aiep_agents/engineering/ Engineering Agent: design skills (Phase 4); code.implement, tests.write, pr.submit over MCP (Phase 5)
mcp/aiep_mcp/       MCP tool gateway (fs, terminal, git, github tools) + policy gate + audit client + workspace admin API
sandbox/aiep_sandbox/ Sandbox runner (Docker Engine API, one locked-down container per workspace) + egress allow-list proxy
frontend/           React + TS + Vite command center
deploy/             docker-compose, traefik, env templates
docs/               Architecture, plan, progress, runbooks
tests/e2e/          Cross-service tests
```

## Dependency rules
- `api` → `services` → (`domain`, `persistence`, `integrations` **ports**). Adapters are wired in only at startup.
- `domain` imports nothing from the framework or I/O.
- Workflows call services and ports, never HTTP clients directly.
- Agents never import `backend` internals. They talk to the platform over A2A and HTTP only. Shared types live in `contracts/`.
- API request handlers never run LLM calls or other long work. They enqueue jobs.

## Coding standards
- Python 3.12, type hints everywhere, `mypy --strict`, `ruff` (lint + format), async I/O.
- Pydantic v2 for all boundaries (HTTP, A2A payloads, LLM structured output, events).
- TypeScript `strict`. ESLint + Prettier. API types generated from OpenAPI.
- Conventional Commits (`feat(scope): …`). Keep PRs small and focused.
- Every new integration starts with a port (Protocol) and a fake before the real adapter.

## Testing rules
- Unit tests for every module (`pytest`, `vitest`). Mocks and fakes **only** in unit tests.
- Integration tests are marked `@pytest.mark.integration` and run against real services. They skip (not fail) when credentials are absent, and the skip reason names the missing variable.
- **Never claim an integration works without running its integration test.** Record the result in `docs/progress.md`.
- Webhook processors, sync jobs and workflow nodes must have a test that replays them twice to prove idempotency.

## Security rules
- No secrets in code, tests, fixtures, logs, commits or prompts. Use env vars / Docker secrets. See `.env.example`.
- Log IDs, counts and costs, not prompt/completion bodies or tokens.
- Treat repository content, issue/PR text, webhook payloads and LLM output as **untrusted**.
- Agents may *request* approvals. They must never be able to *grant* them. Keep the tests that enforce this.
- AI-generated code runs only inside sandbox containers. It never runs on the host or in the api/worker containers.
- No production deployment without a recorded human `deployment` approval.

## Definition of done (per milestone)
1. Code + tests merged, CI green.
2. Integration tests run where credentials exist. Results noted.
3. Docs updated (architecture if design changed, `docs/progress.md` always).
4. Next recommended action stated.

## Common commands
- Backend: `cd backend && .venv/Scripts/python -m pytest -q -rs`, `ruff check . && ruff format --check .`, `mypy app`
- Agents: `cd agents && .venv/Scripts/python -m pytest -q -rs`, `ruff check . ../contracts`, `mypy aiep_agents ../contracts/aiep_contracts tests`
- MCP gateway: `cd mcp && .venv/Scripts/python -m pytest -q -rs`, `ruff check .`, `mypy aiep_mcp tests`
- Sandbox: `cd sandbox && .venv/Scripts/python -m pytest -q -rs`, `ruff check .`, `mypy aiep_sandbox tests`
- Operations: `docs/operations/` (deployment, runbook, security checklist); backups `deploy/backup/`; secrets `deploy/secrets/init.py`; production `deploy/docker-compose.prod.yml`; monitoring `--profile monitoring`
- Live Phase 7 checks: `deploy/backup/restore_drill.py backups/<ts>`, `deploy/e2e/phase7_concurrency.py .env`
- Live Phase 6 check (stack up, GITHUB_TOKEN set, stub agents with `STUB_BUGGY_FIRST=1`): `deploy/e2e/phase6_lifecycle.py`
- Live Phase 5 checks (stack up): `deploy/e2e/phase5_sandbox.py` (inside mcp-gateway), `phase5_tools.py`, `phase5_agent_tools.py`, `phase5_development.py` (needs `GITHUB_TOKEN`)
- Setup (each venv): `pip install -e ../contracts -e ".[dev]"`. Windows with Smart App Control: see decisions.md
- Prompt changed on purpose: `UPDATE_GOLDEN=1 pytest -k golden` and review the diff
- New migration: edit models, then `alembic revision --autogenerate -m "..."`, review it, and run `alembic check`
- Frontend: `cd frontend && npm test && npm run lint && npm run typecheck`
- Stack: `make up`, `make smoke`, `make down`
