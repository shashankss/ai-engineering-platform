"""A2A HTTP client (mocked transport), artifact stores, agent registry and the Agent Control Center API."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiep_contracts.a2a import CARD_PATH, TaskState
from aiep_contracts.skills import SKILL_REQUEST_KEY, SkillRequest
from httpx import AsyncClient

from app.domain.enums import AgentRole
from app.integrations.a2a.http import A2AHttpClient
from app.integrations.a2a.port import AgentClientError
from app.integrations.storage.local import LocalArtifactStore, MemoryArtifactStore
from app.integrations.storage.port import ArtifactNotFound
from app.persistence.db import Database
from app.services.agents import infer_role, refresh_registry
from tests.fakes.agents import SUPERVISOR_URL, FakeAgentClient, supervisor_card

URL = "http://supervisor-agent:8080/a2a"


def task_json(state: str = "completed") -> dict[str, Any]:
    return {"kind": "task", "id": "t-1", "contextId": "c-1", "status": {"state": state}}


class Recorder:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def body(self, i: int) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.requests[i].content)
        return data


def client_for(responses: list[httpx.Response | Exception]) -> tuple[A2AHttpClient, Recorder]:
    rec = Recorder(responses)
    return A2AHttpClient("tok-123", backoff=0, transport=httpx.MockTransport(rec)), rec


def rpc(result: Any = None, error: dict[str, Any] | None = None) -> httpx.Response:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": "1"}
    body.update({"error": error} if error else {"result": result})
    return httpx.Response(200, json=body)


def skill_request() -> SkillRequest:
    return SkillRequest(skill="srs.generate", project_id=uuid.uuid4(), inputs={"requirement_text": "x"})


class TestA2AHttpClient:
    async def test_send_is_spec_shaped_and_authenticated(self) -> None:
        c, rec = client_for([rpc(task_json())])
        req = skill_request()
        task = await c.send(URL, req, message_id="m-1", instruction="Write the SRS")
        assert task.status.state == TaskState.COMPLETED
        sent = rec.body(0)
        assert sent["method"] == "message/send"
        msg = sent["params"]["message"]
        assert (msg["messageId"], msg["role"], msg["contextId"]) == ("m-1", "user", str(req.project_id))
        assert msg["parts"][0] == {"kind": "text", "text": "Write the SRS"}
        assert msg["parts"][1]["data"][SKILL_REQUEST_KEY]["skill"] == "srs.generate"
        assert sent["params"]["configuration"]["blocking"] is True
        assert rec.requests[0].headers["authorization"] == "Bearer tok-123"

    async def test_transient_errors_retried_with_same_message_id(self) -> None:
        c, rec = client_for([httpx.ConnectError("down"), httpx.Response(503), rpc(task_json())])
        await c.send(URL, skill_request(), message_id="m-7")
        assert len(rec.requests) == 3
        assert {rec.body(i)["params"]["message"]["messageId"] for i in (1, 2)} == {"m-7"}

    async def test_gives_up_after_attempts(self) -> None:
        c, _ = client_for([httpx.ConnectError("down")] * 3)
        with pytest.raises(AgentClientError) as e:
            await c.send(URL, skill_request(), message_id="m")
        assert e.value.retryable

    @pytest.mark.parametrize(
        ("response", "match"),
        [
            (httpx.Response(401), "credentials"),
            (httpx.Response(400), "HTTP 400"),
            (rpc(error={"code": -32602, "message": "bad params"}), "bad params"),
            (rpc(result={"not": "a task"}), "not an A2A Task"),
        ],
    )
    async def test_permanent_errors(self, response: httpx.Response, match: str) -> None:
        c, rec = client_for([response])
        with pytest.raises(AgentClientError, match=match) as e:
            await c.send(URL, skill_request(), message_id="m")
        assert not e.value.retryable
        assert len(rec.requests) == 1

    async def test_fetch_card(self) -> None:
        card = supervisor_card().wire()
        c, rec = client_for([httpx.Response(200, json=card), httpx.Response(404)])
        got = await c.fetch_card(SUPERVISOR_URL + "/")
        assert got.name == "supervisor-agent"
        assert str(rec.requests[0].url) == SUPERVISOR_URL + CARD_PATH
        with pytest.raises(AgentClientError):
            await c.fetch_card(SUPERVISOR_URL)


class TestArtifactStores:
    async def test_local_store_roundtrip_and_idempotent_put(self, tmp_path: Path) -> None:
        store = LocalArtifactStore(tmp_path)
        obj = await store.put("projects/p/srs/a/v1/srs.json", b'{"a":1}', "application/json")
        assert obj.uri == "local:projects/p/srs/a/v1/srs.json"
        assert obj.size_bytes == 7
        assert await store.get(obj.uri) == b'{"a":1}'
        again = await store.put("projects/p/srs/a/v1/srs.json", b'{"a":1}', "application/json")
        assert again == obj
        with pytest.raises(FileExistsError):
            await store.put("projects/p/srs/a/v1/srs.json", b"changed", "application/json")

    @pytest.mark.parametrize("key", ["../etc/passwd", "/abs/path", "a/../../b", "a//b", "", "a/.hidden"])
    async def test_keys_cannot_escape_the_root(self, tmp_path: Path, key: str) -> None:
        with pytest.raises(ValueError, match="invalid artifact key"):
            await LocalArtifactStore(tmp_path).put(key, b"x", "text/plain")

    async def test_missing_and_foreign_uris(self, tmp_path: Path) -> None:
        store = LocalArtifactStore(tmp_path)
        with pytest.raises(ArtifactNotFound):
            await store.get("local:projects/none.json")
        with pytest.raises(ArtifactNotFound):
            await store.get("s3://bucket/key")
        with pytest.raises(ValueError, match="invalid artifact key"):
            await store.get("local:../../secret")

    async def test_memory_store_same_rules(self) -> None:
        store = MemoryArtifactStore()
        obj = await store.put("a/b.json", b"1", "application/json")
        assert await store.get(obj.uri) == b"1"
        with pytest.raises(ValueError, match="invalid artifact key"):
            await store.put("../x", b"1", "application/json")


class TestRegistry:
    def test_role_inference(self) -> None:
        assert infer_role("supervisor-agent") == AgentRole.SUPERVISOR
        assert infer_role("engineering-agent") == AgentRole.ENGINEERING
        assert infer_role("claude-engineering-agent") is None

    async def test_refresh_upserts_and_reports_failures(self, db: Database) -> None:
        fake = FakeAgentClient()
        r = await refresh_registry(
            db.sessionmaker, fake, [SUPERVISOR_URL, "http://nowhere:8080"], {AgentRole.SUPERVISOR: "m:free"}
        )
        assert r.discovered == ["supervisor-agent"]
        assert list(r.failed) == ["http://nowhere:8080"]
        again = await refresh_registry(db.sessionmaker, fake, [SUPERVISOR_URL])  # idempotent upsert
        assert again.discovered == ["supervisor-agent"]

    async def test_agents_api(self, client: AsyncClient, db: Database, admin_headers: dict[str, str]) -> None:
        await refresh_registry(
            db.sessionmaker, FakeAgentClient(), [SUPERVISOR_URL], {AgentRole.SUPERVISOR: "m:free"}
        )
        agents = (await client.get("/api/v1/agents", headers=admin_headers)).json()
        assert len(agents) == 1
        a = agents[0]
        assert (a["name"], a["role"], a["default_model"]) == ("supervisor-agent", "supervisor", "m:free")
        skills = ["requirements.analyze", "srs.generate", "plan.decompose", "architecture.validate"]
        skills += ["code.review", "deliverable.validate"]
        assert a["skills"] == skills
        assert a["circuit"] == "closed"
        assert (a["active_executions"], a["failed_last_24h"]) == (0, 0)

    async def test_agents_api_needs_auth(self, client: AsyncClient) -> None:
        assert (await client.get("/api/v1/agents")).status_code == 401
        assert (await client.get("/api/v1/approvals")).status_code == 401
