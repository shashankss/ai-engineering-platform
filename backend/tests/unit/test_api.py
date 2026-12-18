from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.persistence.db import Database
from app.persistence.models import AuditEvent, Project, Requirement

REQ = "Build a todo application with user accounts and reminders."


def body(name: str = "Todo App", **kw: Any) -> dict[str, Any]:
    return {"name": name, "requirement_text": REQ, **kw}


async def events(db: Database) -> list[str]:
    async with db.sessionmaker() as s:
        return list((await s.scalars(select(AuditEvent.event_type).order_by(AuditEvent.id))).all())


class TestHealthAndErrors:
    async def test_live(self, client: AsyncClient) -> None:
        r = await client.get("/api/v1/health/live")
        assert r.json() == {"status": "ok"}
        assert r.headers["x-request-id"]

    async def test_ready_checks_db_and_redis(self, client: AsyncClient) -> None:
        r = await client.get("/api/v1/health/ready")
        assert r.status_code == 200
        assert r.json()["checks"] == {"database": "ok", "redis": "ok"}

    async def test_unauthenticated_is_problem_json(self, client: AsyncClient) -> None:
        r = await client.get("/api/v1/projects")
        assert r.status_code == 401
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["title"] == "Unauthorized"

    async def test_validation_error_is_problem_json(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        r = await client.post(
            "/api/v1/projects", json={"name": "x", "requirement_text": "short"}, headers=admin_headers
        )
        assert r.status_code == 422
        assert {tuple(e["loc"])[-1] for e in r.json()["errors"]} == {"name", "requirement_text"}


class TestAuth:
    async def test_bootstrap_admin_can_login_and_read_me(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        r = await client.get("/api/v1/auth/me", headers=admin_headers)
        assert r.status_code == 200
        assert r.json()["role"] == "admin"

    @pytest.mark.parametrize("email", ["admin@example.com", "nobody@example.com"])
    async def test_bad_login_same_response(self, client: AsyncClient, db: Database, email: str) -> None:
        r = await client.post("/api/v1/auth/login", json={"email": email, "password": "wrong"})
        assert r.status_code == 401
        assert r.json()["detail"] == "Invalid email or password"
        assert "user.login_failed" in await events(db)

    async def test_internal_domain_email_can_log_in(self, client: AsyncClient, db: Database) -> None:
        from app.domain.enums import UserRole
        from tests.conftest import login, make_user

        await make_user(db, "ops@corp.local", UserRole.MEMBER)
        assert (await login(client, "OPS@corp.local"))["Authorization"].startswith("Bearer ")

    async def test_garbage_token_rejected(self, client: AsyncClient) -> None:
        r = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401


class TestRBAC:
    async def test_viewer_cannot_create_project(
        self, client: AsyncClient, viewer_headers: dict[str, str]
    ) -> None:
        r = await client.post("/api/v1/projects", json=body(), headers=viewer_headers)
        assert r.status_code == 403

    async def test_viewer_can_list(self, client: AsyncClient, viewer_headers: dict[str, str]) -> None:
        assert (await client.get("/api/v1/projects", headers=viewer_headers)).status_code == 200

    async def test_agent_service_token_cannot_use_human_endpoints(
        self, client: AsyncClient, agent_headers: dict[str, str]
    ) -> None:
        # Agents must never act as humans (e.g. approvals). Project creation is a human action too.
        r = await client.post("/api/v1/projects", json=body(), headers=agent_headers)
        assert r.status_code == 403
        assert "human user" in r.json()["detail"]


class TestProjects:
    async def test_create_records_project_requirement_and_events(
        self, client: AsyncClient, admin_headers: dict[str, str], db: Database
    ) -> None:
        r = await client.post("/api/v1/projects", json=body(budget_usd="10.50"), headers=admin_headers)
        assert r.status_code == 202, r.text
        data = r.json()
        assert data["slug"] == "todo-app"
        assert data["status"] == "draft"
        assert data["budget_usd"] == "10.50"
        assert r.headers["location"] == f"/api/v1/projects/{data['id']}"
        async with db.sessionmaker() as s:
            assert (await s.scalar(select(Requirement.raw_text))) == REQ
        evs = await events(db)
        # The lifecycle workflow is queued in the same transaction (the worker picks it up).
        assert evs[-3:] == ["project.created", "requirement.submitted", "workflow.started"]
        assert r.headers["x-workflow-status-url"] == f"/api/v1/projects/{data['id']}/workflow"

    async def test_default_budget_applied(self, client: AsyncClient, admin_headers: dict[str, str]) -> None:
        r = await client.post("/api/v1/projects", json=body(), headers=admin_headers)
        assert r.json()["budget_usd"] == "25.00"

    async def test_slug_deduplicated(self, client: AsyncClient, admin_headers: dict[str, str]) -> None:
        slugs = [
            (await client.post("/api/v1/projects", json=body(), headers=admin_headers)).json()["slug"]
            for _ in range(3)
        ]
        assert slugs == ["todo-app", "todo-app-2", "todo-app-3"]

    async def test_idempotency_key_replays_and_rejects_mismatch(
        self, client: AsyncClient, admin_headers: dict[str, str], db: Database
    ) -> None:
        h = {**admin_headers, "Idempotency-Key": "abc-123"}
        r1 = await client.post("/api/v1/projects", json=body(), headers=h)
        r2 = await client.post("/api/v1/projects", json=body(), headers=h)
        assert r2.status_code == 202
        assert r2.headers["idempotent-replayed"] == "true"
        assert r1.json()["id"] == r2.json()["id"]
        async with db.sessionmaker() as s:
            assert len((await s.scalars(select(Project))).all()) == 1
        r3 = await client.post("/api/v1/projects", json=body("Other"), headers=h)
        assert r3.status_code == 409

    async def test_list_paginates_newest_first(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        for i in range(5):
            await client.post("/api/v1/projects", json=body(f"Project {i}"), headers=admin_headers)
        seen: list[str] = []
        cursor = None
        while True:
            params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
            page = (await client.get("/api/v1/projects", params=params, headers=admin_headers)).json()
            seen += [p["name"] for p in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert seen == [f"Project {i}" for i in range(4, -1, -1)]

    async def test_invalid_cursor_is_400(self, client: AsyncClient, admin_headers: dict[str, str]) -> None:
        r = await client.get("/api/v1/projects", params={"cursor": "!!"}, headers=admin_headers)
        assert r.status_code == 400

    async def test_detail_summary_and_timeline(
        self, client: AsyncClient, admin_headers: dict[str, str]
    ) -> None:
        pid = (await client.post("/api/v1/projects", json=body(), headers=admin_headers)).json()["id"]
        d = (await client.get(f"/api/v1/projects/{pid}", headers=admin_headers)).json()
        assert d["latest_requirement"]["revision"] == 1
        assert d["summary"] == {"tasks_by_status": {}, "pending_approvals": 0, "active_executions": 0}
        t = (await client.get(f"/api/v1/projects/{pid}/timeline", headers=admin_headers)).json()
        assert [e["event_type"] for e in t["items"]] == [
            "workflow.started",
            "requirement.submitted",
            "project.created",
        ]

    async def test_missing_project_404(self, client: AsyncClient, admin_headers: dict[str, str]) -> None:
        r = await client.get("/api/v1/projects/00000000-0000-0000-0000-000000000000", headers=admin_headers)
        assert r.status_code == 404

    async def test_overview(self, client: AsyncClient, admin_headers: dict[str, str]) -> None:
        await client.post("/api/v1/projects", json=body(), headers=admin_headers)
        o = (await client.get("/api/v1/analytics/overview", headers=admin_headers)).json()
        assert o["projects_by_status"] == {"draft": 1}
        assert o["pending_approvals"] == 0
