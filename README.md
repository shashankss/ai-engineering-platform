# AI Engineering Platform

Self-hosted platform where collaborating AI agents (an OpenAI Supervisor and a Claude Engineering Agent, both reached through OpenRouter) take a software requirement through spec, planning, architecture, code, tests, PRs and release preparation. Humans approve the critical stages.

**Status:** Phase 1 (foundation) code complete. See [docs/progress.md](docs/progress.md).

## Quick start (Docker)

```bash
cp .env.example .env          # then set real secrets and BOOTSTRAP_ADMIN_*
make up                       # traefik, frontend, api, worker, postgres, redis, minio (+ migrations)
make smoke                    # login -> create project -> project.created arrives over SSE
```
Open http://localhost and sign in with the bootstrap admin.

## Local development (no Docker)

```bash
cd backend && python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"   # bin/ on Linux/macOS
.venv/Scripts/python -m pytest -q -rs        # unit tests (SQLite + fake Redis)
TEST_POSTGRES_URL=postgresql+asyncpg://u:p@localhost/empty_db pytest -m integration   # real PostgreSQL
cd ../frontend && npm install && npm test && npm run dev   # UI on :5173, proxies /api to :8000
```

- Architecture: [docs/architecture/system-architecture.md](docs/architecture/system-architecture.md)
- Integrations: [docs/architecture/integration-design.md](docs/architecture/integration-design.md)
- Data model: [docs/architecture/data-model.md](docs/architecture/data-model.md)
- API and events: [docs/architecture/api-contracts.md](docs/architecture/api-contracts.md)
- Plan: [docs/implementation-plan.md](docs/implementation-plan.md)
- Contributor rules: [AGENTS.md](AGENTS.md)
