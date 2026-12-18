COMPOSE = docker compose -f deploy/docker-compose.yml --env-file .env
PY = backend/.venv/Scripts/python   # Windows venv; use backend/.venv/bin/python on Linux/macOS

.PHONY: up down logs ps test test-backend test-frontend lint smoke

up:            ; $(COMPOSE) up -d --build
down:          ; $(COMPOSE) down
logs:          ; $(COMPOSE) logs -f --tail=100
ps:            ; $(COMPOSE) ps
test: test-backend test-frontend
test-backend:  ; cd backend && $(CURDIR)/$(PY) -m pytest -q -rs
test-frontend: ; cd frontend && npm test
lint:
	cd backend && $(CURDIR)/$(PY) -m ruff check . && $(CURDIR)/$(PY) -m ruff format --check . && $(CURDIR)/$(PY) -m mypy app
	cd frontend && npm run lint && npm run typecheck
smoke:         ; bash deploy/smoke.sh
