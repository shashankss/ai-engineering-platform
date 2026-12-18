"""A2A server wrapper over real HTTP semantics (ASGI transport): discovery, auth, JSON-RPC methods."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiep_contracts.a2a import CARD_PATH, Task, TaskState
from aiep_contracts.skills import SKILL_FAILURE_KEY, SKILL_REQUEST_KEY, SKILL_RESULT_KEY
from aiep_contracts.supervisor import SKILL_ANALYZE
from httpx import ASGITransport, AsyncClient

from aiep_agents.common.llm.port import StructuredOutputError
from aiep_agents.common.server import create_a2a_app
from aiep_agents.supervisor.agent import SupervisorAgent
from tests.fakes import FREE, FakeGateway, analysis

TOKEN = "a2a-test-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class SlowGateway(FakeGateway):
    def __init__(self) -> None:
        super().__init__({"RequirementAnalysis": analysis()})
        self.release = asyncio.Event()

    async def structured(self, request: Any, schema: Any) -> Any:
        await self.release.wait()
        return await super().structured(request, schema)


def app_for(gw: FakeGateway) -> Any:
    return create_a2a_app(SupervisorAgent(gw, model=FREE), public_url="http://sup:8080", token=TOKEN)


@pytest.fixture
async def client() -> AsyncIterator[tuple[AsyncClient, FakeGateway]]:
    gw = FakeGateway({"RequirementAnalysis": analysis()})
    async with AsyncClient(transport=ASGITransport(app=app_for(gw)), base_url="http://sup") as c:
        yield c, gw


def send(
    skill: str = SKILL_ANALYZE, *, message_id: str | None = None, blocking: bool = True
) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "message/send",
        "params": {
            "message": {
                "kind": "message",
                "messageId": message_id or str(uuid.uuid4()),
                "role": "user",
                "parts": [
                    {"kind": "text", "text": "please"},
                    {
                        "kind": "data",
                        "data": {
                            SKILL_REQUEST_KEY: {
                                "skill": skill,
                                "project_id": str(uuid.uuid4()),
                                "inputs": {"requirement_text": "A to-do app for small teams."},
                            }
                        },
                    },
                ],
            },
            "configuration": {"blocking": blocking},
        },
    }


async def test_card_is_public_and_spec_shaped(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, _ = client
    card = (await c.get(CARD_PATH)).json()
    assert card["name"] == "supervisor-agent"
    assert card["url"] == "http://sup:8080/a2a"
    assert card["preferredTransport"] == "JSONRPC"
    assert {s["id"] for s in card["skills"]} >= {SKILL_ANALYZE}
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"


async def test_a2a_requires_bearer_token(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, gw = client
    assert (await c.post("/a2a", json=send())).status_code == 401
    assert (await c.post("/a2a", json=send(), headers={"Authorization": "Bearer nope"})).status_code == 401
    assert gw.requests == []


async def test_blocking_send_completes_with_result_artifact(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, _ = client
    body = (await c.post("/a2a", json=send(), headers=AUTH)).json()
    task = Task.model_validate(body["result"])
    assert task.status.state == TaskState.COMPLETED
    assert task.artifacts
    result = task.artifacts[0].data()
    assert result is not None
    assert result[SKILL_RESULT_KEY]["output"]["summary"] == "A to-do app for small teams."
    assert result[SKILL_RESULT_KEY]["usage"][0]["model"] == FREE


async def test_repeated_message_id_does_not_rerun(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, gw = client
    mid = str(uuid.uuid4())
    first = (await c.post("/a2a", json=send(message_id=mid), headers=AUTH)).json()["result"]
    again = (await c.post("/a2a", json=send(message_id=mid), headers=AUTH)).json()["result"]
    assert first["id"] == again["id"]
    assert len(gw.requests) == 1


async def test_unknown_skill_rejected(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, _ = client
    task = (await c.post("/a2a", json=send("code.implement"), headers=AUTH)).json()["result"]
    assert task["status"]["state"] == "rejected"


async def test_failure_reports_usage(client: tuple[AsyncClient, FakeGateway]) -> None:
    c, gw = client
    gw.outputs["RequirementAnalysis"] = StructuredOutputError("invalid JSON")
    task = Task.model_validate((await c.post("/a2a", json=send(), headers=AUTH)).json()["result"])
    assert task.status.state == TaskState.FAILED
    assert task.status.message is not None
    failure = task.status.message.data()
    assert failure is not None
    assert failure[SKILL_FAILURE_KEY]["error_class"] == "StructuredOutputError"
    assert len(failure[SKILL_FAILURE_KEY]["usage"]) == 1


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"jsonrpc": "2.0", "id": 1, "method": "nope", "params": {}}, -32601),
        ({"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": {}}}, -32602),
        ({"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"id": "missing"}}, -32001),
        ({"id": 1}, -32600),
    ],
)
async def test_jsonrpc_errors(
    client: tuple[AsyncClient, FakeGateway], payload: dict[str, Any], code: int
) -> None:
    c, _ = client
    body = (await c.post("/a2a", json=payload, headers=AUTH)).json()
    assert body["error"]["code"] == code
    assert "result" not in body


async def test_non_blocking_then_poll_and_cancel() -> None:
    gw = SlowGateway()
    async with AsyncClient(transport=ASGITransport(app=app_for(gw)), base_url="http://sup") as c:
        task = (await c.post("/a2a", json=send(blocking=False), headers=AUTH)).json()["result"]
        assert task["status"]["state"] in ("submitted", "working")
        get = {"jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": task["id"]}}
        gw.release.set()
        for _ in range(50):
            state = (await c.post("/a2a", json=get, headers=AUTH)).json()["result"]["status"]["state"]
            if state == "completed":
                break
            await asyncio.sleep(0.01)
        assert state == "completed"
        cancel = {"jsonrpc": "2.0", "id": 3, "method": "tasks/cancel", "params": {"id": task["id"]}}
        assert (await c.post("/a2a", json=cancel, headers=AUTH)).json()["error"]["code"] == -32002

        gw.release.clear()
        task = (await c.post("/a2a", json=send(blocking=False), headers=AUTH)).json()["result"]
        await asyncio.sleep(0.01)
        cancel["params"] = {"id": task["id"]}
        assert (await c.post("/a2a", json=cancel, headers=AUTH)).json()["result"]["status"][
            "state"
        ] == "canceled"


def test_refuses_to_start_without_token() -> None:
    with pytest.raises(ValueError, match="AGENT_A2A_TOKEN"):
        create_a2a_app(SupervisorAgent(FakeGateway({}), model=FREE), public_url="http://x", token="")
