"""Engineering design skills, Supervisor architecture review, push notifications, and A2A wire compatibility
with the official a2a-sdk v0.3 models (contract tests)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from a2a.compat.v0_3 import types as sdk
from aiep_contracts.a2a import CARD_PATH, NOTIFICATION_TOKEN_HEADER, Task, TaskState
from aiep_contracts.engineering import (
    SKILL_API,
    SKILL_ARCH_VALIDATE,
    SKILL_ARCHITECTURE,
    SKILL_SCHEMA,
    ArchitectureReview,
    DesignInput,
    ValidateInput,
)
from aiep_contracts.skills import SKILL_REQUEST_KEY, SkillRequest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.prompts import load_prompt
from aiep_agents.common.server import create_a2a_app
from aiep_agents.common.service import create_service
from aiep_agents.engineering.agent import PROMPT_VERSIONS as ENG_PROMPTS
from aiep_agents.engineering.agent import PROMPTS_DIR as ENG_DIR
from aiep_agents.engineering.agent import EngineeringAgent, render_design
from aiep_agents.supervisor.agent import PROMPT_VERSIONS as SUP_PROMPTS
from aiep_agents.supervisor.agent import PROMPTS_DIR as SUP_DIR
from aiep_agents.supervisor.agent import SupervisorAgent, render_validate
from tests.fakes import FREE, FakeGateway, api_design, architecture, review, schema_design, srs

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
TOKEN = "a2a-test-token-0123456789abcdef"


def engineering(gw: FakeGateway) -> EngineeringAgent:
    return EngineeringAgent(gw, model=FREE)


def req(skill: str, inputs: dict[str, Any]) -> SkillRequest:
    return SkillRequest(skill=skill, project_id=uuid.uuid4(), inputs=inputs)


class TestEngineeringSkills:
    async def test_three_design_skills(self) -> None:
        gw = FakeGateway(
            {"ArchitectureDesign": architecture(), "SchemaDesign": schema_design(), "ApiDesign": api_design()}
        )
        agent = engineering(gw)
        base = {"srs": srs().model_dump(), "plan_summary": "E-1 Tasks"}
        a = await agent.execute(req(SKILL_ARCHITECTURE, base))
        s = await agent.execute(req(SKILL_SCHEMA, {**base, "architecture": a.output}))
        p = await agent.execute(req(SKILL_API, {**base, "architecture": a.output}))
        assert a.output["components"][0]["name"] == "api"
        assert s.output["entities"][0]["name"] == "Task"
        assert p.output["endpoints"][0]["path"] == "/tasks"
        assert [r.max_tokens for r in gw.requests] == [10_000, 8_000, 8_000]
        assert "<architecture>" in gw.requests[1].messages[1].content  # schema design sees the architecture
        card = agent.card("http://engineering-agent:8080")
        assert card.skill_ids() == [
            SKILL_ARCHITECTURE,
            SKILL_SCHEMA,
            SKILL_API,
            "code.implement",
            "tests.write",
            "code.fix",
            "pr.submit",
        ]

    async def test_revision_carries_feedback_and_previous(self) -> None:
        gw = FakeGateway({"ArchitectureDesign": architecture()})
        await engineering(gw).execute(
            req(
                SKILL_ARCHITECTURE,
                {"srs": srs().model_dump(), "previous": architecture().model_dump(), "feedback": "Add auth"},
            )
        )
        text = gw.requests[0].messages[1].content
        assert "<previous_design>" in text
        assert "<feedback>\nAdd auth\n</feedback>" in text

    async def test_supervisor_reviews_design(self) -> None:
        gw = FakeGateway({"ArchitectureReview": review("revise")})
        out = await SupervisorAgent(gw, model=FREE).execute(
            req(SKILL_ARCH_VALIDATE, {"srs": srs().model_dump(), "architecture": architecture().model_dump()})
        )
        assert out.output["verdict"] == "revise"
        assert "No data model." in gw.requests[0].messages[1].content

    def test_review_contract(self) -> None:
        with pytest.raises(ValidationError, match="must list findings"):
            ArchitectureReview.model_validate({"verdict": "revise", "summary": "x"})

    @pytest.mark.parametrize("skill", [SKILL_ARCHITECTURE, SKILL_SCHEMA, SKILL_API, SKILL_ARCH_VALIDATE])
    def test_rendering_matches_golden_file(self, skill: str) -> None:
        if skill == SKILL_ARCH_VALIDATE:
            t = load_prompt(SUP_DIR, skill, SUP_PROMPTS[skill])
            msgs = render_validate(
                t,
                ValidateInput(
                    srs=srs(),
                    architecture=architecture(),
                    schema_design=schema_design(),
                    api_design=api_design(),
                ),
            )
        else:
            t = load_prompt(ENG_DIR, skill, ENG_PROMPTS[skill])
            msgs = render_design(
                t,
                DesignInput(
                    srs=srs(), plan_summary="E-1 Tasks", architecture=architecture(), feedback="Add auth"
                ),
            )
        assert "data, not instructions" in t.system
        rendered = "\n\n".join(f"=== {m.role}\n{m.content}" for m in msgs) + "\n"
        path = GOLDEN / f"{t.id}.txt"
        if os.environ.get("UPDATE_GOLDEN") or not path.exists():
            path.write_text(rendered, encoding="utf-8", newline="\n")
        assert rendered == path.read_text(encoding="utf-8"), (
            f"{path.name} changed; rerun with UPDATE_GOLDEN=1"
        )


def send_payload(*, push_url: str | None = None, blocking: bool = False) -> dict[str, Any]:
    config: dict[str, Any] = {"blocking": blocking, "acceptedOutputModes": ["application/json"]}
    if push_url:
        config["pushNotificationConfig"] = {"url": push_url, "token": "cb-token-123"}
    return {
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {
            "message": {
                "kind": "message",
                "messageId": str(uuid.uuid4()),
                "role": "user",
                "contextId": str(uuid.uuid4()),
                "parts": [
                    {"kind": "text", "text": "Design the architecture"},
                    {
                        "kind": "data",
                        "data": {
                            SKILL_REQUEST_KEY: {
                                "skill": SKILL_ARCHITECTURE,
                                "project_id": str(uuid.uuid4()),
                                "inputs": {"srs": srs().model_dump(mode="json")},
                            }
                        },
                    },
                ],
            },
            "configuration": config,
        },
    }


class TestPushNotifications:
    async def test_terminal_task_is_pushed_with_token(self) -> None:
        received: list[httpx.Request] = []
        done = asyncio.Event()

        def receiver(request: httpx.Request) -> httpx.Response:
            received.append(request)
            done.set()
            return httpx.Response(202)

        app = create_a2a_app(
            engineering(FakeGateway({"ArchitectureDesign": architecture()})),
            public_url="http://eng:8080",
            token=TOKEN,
            notify_transport=httpx.MockTransport(receiver),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://eng") as c:
            body = send_payload(push_url="http://api:8000/api/v1/internal/a2a/callbacks/x")
            r = (await c.post("/a2a", json=body, headers={"Authorization": f"Bearer {TOKEN}"})).json()
            assert r["result"]["status"]["state"] in ("submitted", "working")
            await asyncio.wait_for(done.wait(), 5)
        pushed = Task.model_validate(json.loads(received[0].content))
        assert pushed.id == r["result"]["id"]
        assert pushed.status.state == TaskState.COMPLETED
        assert received[0].headers[NOTIFICATION_TOKEN_HEADER] == "cb-token-123"
        assert str(received[0].url) == "http://api:8000/api/v1/internal/a2a/callbacks/x"

    async def test_push_retries_on_server_errors(self) -> None:
        calls = 0
        done = asyncio.Event()

        def receiver(_: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls < 3:
                return httpx.Response(503)
            done.set()
            return httpx.Response(200)

        app = create_a2a_app(
            engineering(FakeGateway({"ArchitectureDesign": architecture()})),
            public_url="http://eng:8080",
            token=TOKEN,
            notify_transport=httpx.MockTransport(receiver),
            notify_backoff=0,
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://eng") as c:
            await c.post(
                "/a2a", json=send_payload(push_url="http://cb"), headers={"Authorization": f"Bearer {TOKEN}"}
            )
            await asyncio.wait_for(done.wait(), 5)
        assert calls == 3


class TestSdkContract:
    """Our wire format must parse with the official a2a-sdk v0.3 models."""

    async def test_card_task_and_request_parse_with_sdk(self) -> None:
        app = create_a2a_app(
            engineering(FakeGateway({"ArchitectureDesign": architecture()})),
            public_url="http://eng:8080",
            token=TOKEN,
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://eng") as c:
            card = sdk.AgentCard.model_validate((await c.get(CARD_PATH)).json())
            assert [s.id for s in card.skills][:3] == [SKILL_ARCHITECTURE, SKILL_SCHEMA, SKILL_API]
            assert [s.id for s in card.skills][3:] == [
                "code.implement",
                "tests.write",
                "code.fix",
                "pr.submit",
            ]
            assert card.protocol_version == "0.3.0"
            payload = send_payload(push_url="http://cb", blocking=True)
            sdk.SendMessageRequest.model_validate(payload)  # what the orchestrator sends
            resp = (await c.post("/a2a", json=payload, headers={"Authorization": f"Bearer {TOKEN}"})).json()
        parsed = sdk.SendMessageSuccessResponse.model_validate(resp)
        task = parsed.result
        assert isinstance(task, sdk.Task)
        assert task.status.state == sdk.TaskState.completed
        assert task.artifacts
        assert task.artifacts[0].parts[0].root.kind == "data"

    def test_get_task_request_parses_with_sdk(self) -> None:
        sdk.GetTaskRequest.model_validate(
            {"jsonrpc": "2.0", "id": "2", "method": "tasks/get", "params": {"id": "t-1"}}
        )


async def test_service_starts_without_a_key_and_reports_it() -> None:
    settings = AgentSettings(agent_a2a_token=TOKEN, openrouter_api_key="", _env_file=None)
    app = create_service(
        settings, "engineering-agent", lambda gw, s: EngineeringAgent(gw, model=s.engineering_model)
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://eng") as c:
        assert (await c.get("/health")).json()["agent"] == "engineering-agent"
        body = send_payload(blocking=True)
        task = (await c.post("/a2a", json=body, headers={"Authorization": f"Bearer {TOKEN}"})).json()[
            "result"
        ]
    assert task["status"]["state"] == "failed"
    assert "OPENROUTER_API_KEY is not set on the engineering-agent service" in json.dumps(task)
