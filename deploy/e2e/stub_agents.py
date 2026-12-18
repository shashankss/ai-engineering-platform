#!/usr/bin/env python
"""Supervisor or Engineering agent with a scripted LLM, for live end-to-end checks without an OpenRouter key.

Runs the real agent (skills, versioned prompts, metering, A2A server with push notifications, MCP tool client);
only the LLM gateway is replaced by canned, schema-valid answers. For code.implement and tests.write the script
plays a short tool-calling session against the real MCP gateway: it writes a small module and a test, installs
pytest in the sandbox and runs it. STUB_DELAY_SECONDS makes every skill take that long (to restart the worker
while an agent is working). Run in place of the real containers (same network alias; the engineering stub also
needs the tools network to reach the MCP gateway):

  docker compose -f deploy/docker-compose.yml --env-file .env stop supervisor-agent engineering-agent
  for role in supervisor engineering; do
    docker run -d --rm --name aiep-stub-$role --network aiep_core --network-alias $role-agent \
      --env-file .env -e AGENT_PUBLIC_URL=http://$role-agent:8080 -e STUB_DELAY_SECONDS=15 \
      -e GITHUB_TOKEN= -e MCP_TOKEN_SECRET= -e MCP_ADMIN_TOKEN= -e TOOL_AUDIT_TOKEN= -e SANDBOX_RUNNER_TOKEN= \
      -v "$PWD/deploy/e2e/stub_agents.py:/srv/stub_agents.py:ro" aiep-engineering-agent \
      python /srv/stub_agents.py $role
  done
  docker network connect --alias engineering-agent aiep_tools aiep-stub-engineering   # reach the MCP gateway
  # While the stubs run, restart platform services with --no-deps (`up -d --no-deps api worker`): the worker
  # depends on the agents, so a plain `up` starts the real agents again and both answer under one alias.
  # afterwards: docker stop aiep-stub-supervisor aiep-stub-engineering; docker compose ... up -d supervisor-agent engineering-agent
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from decimal import Decimal

import json
import re

import uvicorn
from aiep_contracts.engineering import ApiDesign, ArchitectureDesign, ArchitectureReview, SchemaDesign
from aiep_contracts.supervisor import SRS, RequirementAnalysis, WorkPlan

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.port import ChatRequest, ChatResult, T, ToolCall
from aiep_agents.common.server import create_a2a_app
from aiep_agents.engineering.agent import EngineeringAgent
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
    "ArchitectureDesign": {
        "overview": "Modular monolith: React SPA, FastAPI REST API, PostgreSQL.",
        "style": "modular monolith",
        "components": [
            {"name": "web", "responsibility": "Single-page UI", "technology": "React + TypeScript", "interfaces": ["REST /api/v1"]},
            {"name": "api", "responsibility": "Tasks, assignment and the due-this-week view", "technology": "FastAPI"},
            {"name": "db", "responsibility": "Persistence", "technology": "PostgreSQL 16"},
        ],
        "decisions": [{"id": "ADR-1", "title": "Modular monolith", "decision": "One deployable", "rationale": "Small team, small scope"}],
        "security": "OIDC login; role checks: leads assign, members create.",
        "requirement_mapping": [
            {"requirement_id": "FR-1", "approach": "POST /tasks"},
            {"requirement_id": "FR-2", "approach": "PATCH /tasks/{id}/assignee"},
        ],
        "diagram_mermaid": "flowchart LR\n  web --> api --> db",
    },
    "SchemaDesign": {
        "entities": [
            {"name": "User", "fields": [{"name": "id", "type": "uuid"}, {"name": "role", "type": "varchar(16)"}]},
            {
                "name": "Task",
                "fields": [
                    {"name": "id", "type": "uuid"},
                    {"name": "title", "type": "text"},
                    {"name": "due_date", "type": "date", "nullable": True},
                    {"name": "assignee_id", "type": "uuid", "nullable": True},
                ],
                "relations": ["Task.assignee_id -> User.id"],
            },
        ],
        "indexes": ["task(assignee_id)", "task(due_date)"],
    },
    "ApiDesign": {
        "auth_scheme": "Bearer JWT (OIDC)",
        "endpoints": [
            {"method": "POST", "path": "/tasks", "summary": "Create a task", "requirement_ids": ["FR-1"]},
            {"method": "PATCH", "path": "/tasks/{id}/assignee", "summary": "Assign a task", "requirement_ids": ["FR-2"]},
            {"method": "GET", "path": "/tasks", "summary": "List tasks (due=this-week)", "requirement_ids": ["FR-3"]},
        ],
    },
    "ArchitectureReview": {
        "verdict": "accept",
        "summary": "Covers all functional requirements; simple and appropriate.",
        "findings": [{"severity": "low", "area": "api", "description": "No pagination on GET /tasks", "suggestion": "Add cursor pagination"}],
        "requirement_coverage": {"FR-1": "covered", "FR-2": "covered", "FR-3": "covered", "NFR-1": "partial"},
    },
    "CodeReview": {
        "verdict": "approve",
        "summary": "Small, focused change with tests for the acceptance criteria.",
        "findings": [{"severity": "low", "area": "maintainability", "description": "Add a module docstring example", "suggestion": "Optional"}],
        "acceptance_coverage": {"AC-1": "covered"},
    },
    "DeliverableReport": {
        "verdict": "ready",
        "summary": "The delivered tasks cover the must requirements of the SRS.",
        "requirement_coverage": {"FR-1": "covered", "FR-2": "covered", "FR-3": "covered", "NFR-1": "partial"},
        "gaps": [],
        "release_notes": "## Release 1\n- Delivered by the AIEP live check",
    },
}
DELAY = float(os.environ.get("STUB_DELAY_SECONDS") or 0)
# Phase 6 rework check: the first implementation has a bug, so CI fails and code.fix has to repair it.
BUGGY_FIRST = os.environ.get("STUB_BUGGY_FIRST", "").lower() in ("1", "true", "yes")
GOOD = '"""Generated for the AIEP live check."""\n\n\ndef add(a: int, b: int) -> int:\n    """Return the sum of a and b."""\n    return a + b\n'
BUGGY = GOOD.replace("return a + b", "return a - b  # deliberate bug: the rework loop must catch and fix it")


def _module(request: ChatRequest) -> str:
    """A module name for the task, from the 'Plan ref' / title in the prompt (stable per task)."""
    text = request.messages[1].content if len(request.messages) > 1 else ""
    m = re.search(r"<task>\s*(.+)", text)
    title = (m.group(1) if m else "task").lower()
    # the project's branch prefix keeps modules of concurrent projects apart (no merge conflicts on main)
    b = re.search(r"on branch ai/([a-z0-9-]+)/", text)
    project = re.sub(r"[^a-z0-9]+", "_", b.group(1))[-12:].strip("_") + "_" if b else ""
    return "aiep_" + project + (re.sub(r"[^a-z0-9]+", "_", title).strip("_")[:30] or "task")


def _tool_script(request: ChatRequest) -> list[tuple[str, dict]] | str:
    """The next scripted step: tool calls, or the final summary once every step has run."""
    turns = sum(1 for m in request.messages if m.role == "assistant")
    mod = _module(request)
    prompt = request.messages[1].content
    if "Implement this task" in prompt:
        steps = [
            [("list_dir", {"path": "."})],
            [("write_file", {"path": f"{mod}.py", "content": BUGGY if BUGGY_FIRST else GOOD})],
        ]
        done = f"Added {mod}.py with add(a, b)."
    elif "Fix the problems reported" in prompt:
        steps = [
            [("read_file", {"path": f"{mod}.py"})],
            [("write_file", {"path": f"{mod}.py", "content": GOOD})],
            [("run_command", {"argv": ["pip", "install", "--user", "--quiet", "pytest"], "timeout_seconds": 300})],
            [("run_command", {"argv": ["python", "-m", "pytest", "-q"], "timeout_seconds": 120})],
        ]
        done = f"add() subtracted instead of adding; fixed {mod}.py and pytest passes."
    else:
        steps = [
            [("write_file", {"path": f"tests/test_{mod}.py", "content": f"from {mod} import add\n\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n\n\ndef test_add_negative() -> None:\n    assert add(-1, 1) == 0\n"})],
            [("write_file", {"path": "conftest.py", "content": "# makes the repository root importable for pytest\n"})],
            [("run_command", {"argv": ["pip", "install", "--user", "--quiet", "pytest"], "timeout_seconds": 300})],
            [("run_command", {"argv": ["python", "-m", "pytest", "-q"], "timeout_seconds": 120})],
        ]
        done = f"Added tests/test_{mod}.py (2 tests); pytest passes in the sandbox."
    return steps[turns] if turns < len(steps) else done


class ScriptedGateway:
    async def chat(self, request: ChatRequest) -> ChatResult:
        if DELAY and not any(m.role == "assistant" for m in request.messages):
            await asyncio.sleep(DELAY)
        if not request.tools:
            return ChatResult("ok", "stub/scripted", "stub", None, 10, 2, Decimal(0), 1)
        step = _tool_script(request)
        if isinstance(step, str):
            return ChatResult(step, "stub/scripted", "stub", None, 100, 20, Decimal(0), 1)
        calls = tuple(ToolCall(f"call_{i}_{name}", name, json.dumps(args)) for i, (name, args) in enumerate(step))
        return ChatResult("", "stub/scripted", "stub", None, 100, 20, Decimal(0), 1, tool_calls=calls)

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        started = time.monotonic()
        if DELAY:
            await asyncio.sleep(DELAY)
        out = schema.model_validate(ANSWERS[schema.__name__])
        prompt_tokens = sum(len(m.content) for m in request.messages) // 4
        call = ChatResult(
            "{}", "stub/scripted", "stub", None, prompt_tokens, 400, Decimal(0), int((time.monotonic() - started) * 1000)
        )
        return out, [call]


if __name__ == "__main__":
    s = AgentSettings()
    role = sys.argv[1] if len(sys.argv) > 1 else "supervisor"
    cls = EngineeringAgent if role == "engineering" else SupervisorAgent
    agent = cls(ScriptedGateway(), model="stub/scripted")
    app = create_a2a_app(agent, public_url=s.agent_public_url, token=s.agent_a2a_token.get_secret_value())
    uvicorn.run(app, host="0.0.0.0", port=8080)  # noqa: S104
