#!/usr/bin/env python
"""Supervisor agent with a scripted LLM, for live end-to-end checks without an OpenRouter key.

Runs the real SupervisorAgent (skills, versioned prompts, metering, A2A server); only the LLM gateway is
replaced by canned, schema-valid answers. Run it in place of the real supervisor-agent container:

  docker compose -f deploy/docker-compose.yml --env-file .env stop supervisor-agent
  docker run -d --rm --name aiep-stub-supervisor --network aiep_core --network-alias supervisor-agent \
     --env-file .env -e AGENT_PUBLIC_URL=http://supervisor-agent:8080 \
     -v "$PWD/deploy/e2e/stub_supervisor.py:/srv/stub_supervisor.py:ro" aiep-supervisor-agent \
     python /srv/stub_supervisor.py
"""

from __future__ import annotations

import time
from decimal import Decimal

import uvicorn
from aiep_contracts.supervisor import SRS, RequirementAnalysis, WorkPlan

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.port import ChatRequest, ChatResult, T
from aiep_agents.common.server import create_a2a_app
from aiep_agents.supervisor.agent import SupervisorAgent

ANSWERS = {
    "RequirementAnalysis": {
        "summary": "Team to-do app with assignment and due dates.",
        "actors": ["team member", "team lead"],
        "key_features": ["tasks", "assignment", "due dates"],
        "ambiguities": ["notifications channel"],
        "complexity": "low",
    },
    "SRS": {
        "title": "Team To-do",
        "summary": "Shared task lists for small teams.",
        "functional_requirements": [
            {"id": "FR-1", "statement": "The system shall let a member create a task.", "priority": "must"},
            {"id": "FR-2", "statement": "The system shall let a lead assign a task.", "priority": "must"},
            {"id": "FR-3", "statement": "The system shall show tasks due this week.", "priority": "should"},
        ],
        "non_functional_requirements": [
            {"id": "NFR-1", "statement": "The system shall answer API calls within 300 ms.", "priority": "should"}
        ],
        "acceptance_criteria": [
            {"id": "AC-1", "given": "a member", "when": "they add a task", "then": "it is listed", "requirement_ids": ["FR-1"]},
            {"id": "AC-2", "given": "a lead", "when": "they assign a task", "then": "the assignee sees it", "requirement_ids": ["FR-2"]},
            {"id": "AC-3", "given": "tasks with due dates", "when": "a member opens 'This week'", "then": "only those are shown", "requirement_ids": ["FR-3"]},
        ],
        "assumptions": ["Web only"],
    },
    "WorkPlan": {
        "summary": "Two epics.",
        "epics": [
            {
                "ref": "E-1",
                "title": "Task management",
                "stories": [
                    {
                        "ref": "S-1.1",
                        "title": "Create and list tasks",
                        "acceptance_criteria": ["AC-1"],
                        "tasks": [
                            {"ref": "T-1.1.1", "title": "Design task schema", "skill": "schema.design"},
                            {"ref": "T-1.1.2", "title": "Implement task API", "depends_on": ["T-1.1.1"]},
                        ],
                    },
                    {"ref": "S-1.2", "title": "Due this week view", "acceptance_criteria": ["AC-3"]},
                ],
            },
            {
                "ref": "E-2",
                "title": "Assignment",
                "depends_on": ["E-1"],
                "stories": [{"ref": "S-2.1", "title": "Assign tasks", "acceptance_criteria": ["AC-2"]}],
            },
        ],
    },
}
MODELS = {"RequirementAnalysis": RequirementAnalysis, "SRS": SRS, "WorkPlan": WorkPlan}


class ScriptedGateway:
    async def chat(self, request: ChatRequest) -> ChatResult:
        return ChatResult("ok", "stub/scripted", "stub", None, 10, 2, Decimal(0), 1)

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        started = time.monotonic()
        out = schema.model_validate(ANSWERS[schema.__name__])
        prompt_tokens = sum(len(m.content) for m in request.messages) // 4
        call = ChatResult(
            "{}", "stub/scripted", "stub", None, prompt_tokens, 400, Decimal(0), int((time.monotonic() - started) * 1000)
        )
        return out, [call]


if __name__ == "__main__":
    s = AgentSettings()
    agent = SupervisorAgent(ScriptedGateway(), model="stub/scripted")
    app = create_a2a_app(agent, public_url=s.agent_public_url, token=s.agent_a2a_token.get_secret_value())
    uvicorn.run(app, host="0.0.0.0", port=8080)  # noqa: S104
