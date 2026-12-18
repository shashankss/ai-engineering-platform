"""Phase 6 agent skills: code.fix (tool loop with feedback), Supervisor code.review, deliverable.validate."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from aiep_contracts.development import DevInput
from aiep_contracts.quality import (
    SKILL_CODE_REVIEW,
    SKILL_DELIVERABLE,
    SKILL_FIX,
    ChangedFile,
    CodeReview,
    CodeReviewInput,
    DeliverableInput,
    DeliverableReport,
    DeliveredTask,
)
from aiep_contracts.skills import SkillRequest
from pydantic import ValidationError

from aiep_agents.common.prompts import load_prompt
from aiep_agents.engineering.agent import PROMPTS_DIR as ENG_DIR
from aiep_agents.engineering.agent import EngineeringAgent
from aiep_agents.engineering.dev import render_fix
from aiep_agents.supervisor.agent import DIFF_BUDGET, SupervisorAgent, render_deliverable, render_review
from aiep_agents.supervisor.agent import PROMPTS_DIR as SUP_DIR
from tests.fakes import FREE, FakeGateway, srs
from tests.unit.test_development import FakeTools, ScriptedLLM, access, answer, connector, task

GOLDEN = Path(__file__).resolve().parents[1] / "golden"


def review(verdict: str = "approve", **kw: Any) -> CodeReview:
    findings = kw.pop(
        "findings",
        []
        if verdict == "approve"
        else [{"severity": "high", "area": "correctness", "description": "add() subtracts"}],
    )
    return CodeReview.model_validate({"verdict": verdict, "summary": "Reviewed.", "findings": findings, **kw})


def review_input() -> CodeReviewInput:
    return CodeReviewInput(
        task=task().model_copy(update={"task_id": "00000000-0000-0000-0000-000000000001"}),
        pr_title="T-1.1.2: Task API",
        pr_url="https://github.com/o/r/pull/7",
        files=[
            ChangedFile(
                filename="app/tasks.py", status="added", additions=3, patch="+def create():\n+    ..."
            )
        ],
        ci={"status": "success", "total": 2, "failed": 0},
        tests_summary="2 tests pass",
        implementation_summary="Added POST /tasks",
    )


def deliverable_input() -> DeliverableInput:
    return DeliverableInput(
        srs=srs().model_dump(mode="json"),
        tasks=[
            DeliveredTask(
                ref="T-1.1.1",
                title="Task schema",
                status="done",
                pr_url="https://github.com/o/r/pull/1",
                ci_status="success",
                review_verdict="approve",
            ),
            DeliveredTask(ref="T-1.1.2", title="Task API", status="blocked", ci_status="failure"),
        ],
        repository="o/r",
    )


def req(skill: str, inputs: dict[str, Any]) -> SkillRequest:
    return SkillRequest(skill=skill, project_id=uuid.uuid4(), inputs=inputs)


async def test_fix_runs_the_tool_loop_with_the_feedback() -> None:
    llm = ScriptedLLM(
        [
            answer("", [("run_command", {"argv": ["python", "-m", "pytest", "-q"]})]),
            answer(
                "", [("write_file", {"path": "app/calc.py", "content": "def add(a, b):\n    return a + b\n"})]
            ),
            answer("add() subtracted; fixed and pytest passes."),
        ]
    )
    inputs = DevInput(
        task=task(), tools=access(), feedback="CI failed: test_add expected 5, got -1", max_steps=5
    )
    out = await EngineeringAgent(llm, model=FREE, tools=connector(FakeTools())).execute(
        req(SKILL_FIX, inputs.model_dump(mode="json"))
    )
    assert out.prompt_version == "code.fix@v1"
    assert out.output["files_changed"] == ["app/calc.py"]
    first = llm.requests[0].messages[1].content
    assert first.index("<feedback>") < first.index("<task>")  # the failure comes first
    assert "expected 5, got -1" in first


async def test_code_review() -> None:
    gw = FakeGateway({"CodeReview": review("request_changes")})
    out = await SupervisorAgent(gw, model=FREE).execute(
        req(SKILL_CODE_REVIEW, review_input().model_dump(mode="json"))
    )
    assert out.output["verdict"] == "request_changes"
    prompt = gw.requests[0].messages[1].content
    assert "<diff>" in prompt
    assert "+def create()" in prompt
    assert "AC-1: a member can add a task" in prompt
    assert gw.requests[0].max_tokens == 4_000


def test_review_diff_budget() -> None:
    big = review_input().model_copy(
        update={"files": [ChangedFile(filename=f"f{i}.py", patch="x" * 30_000) for i in range(4)]}
    )
    t = load_prompt(SUP_DIR, SKILL_CODE_REVIEW, "v1")
    content = render_review(t, big)[1].content
    assert content.count("x" * 30_000) == DIFF_BUDGET // 30_000
    assert "patch omitted: diff budget reached" in content


async def test_deliverable_validate() -> None:
    report = DeliverableReport(
        verdict="not_ready",
        summary="One task blocked.",
        requirement_coverage={"FR-1": "covered", "FR-2": "missing"},
        gaps=["FR-2: assignment is not delivered"],
        release_notes="## Release\n- Task schema",
    )
    gw = FakeGateway({"DeliverableReport": report})
    out = await SupervisorAgent(gw, model=FREE).execute(
        req(SKILL_DELIVERABLE, deliverable_input().model_dump(mode="json"))
    )
    assert out.output["verdict"] == "not_ready"
    assert '"status": "blocked"' in gw.requests[0].messages[1].content


def test_contracts() -> None:
    with pytest.raises(ValidationError, match="must list findings"):
        CodeReview.model_validate({"verdict": "request_changes", "summary": "x"})
    with pytest.raises(ValidationError, match="must list gaps"):
        DeliverableReport.model_validate({"verdict": "not_ready", "summary": "x"})
    sec = review(
        "request_changes",
        findings=[
            {"severity": "critical", "area": "Security", "description": "token in code"},
            {"severity": "low", "area": "security", "description": "minor"},
            {"severity": "high", "area": "tests", "description": "no tests"},
        ],
    )
    assert [f.description for f in sec.security_blockers()] == ["token in code"]


@pytest.mark.parametrize("skill", [SKILL_FIX, SKILL_CODE_REVIEW, SKILL_DELIVERABLE])
def test_rendering_matches_golden_file(skill: str) -> None:
    if skill == SKILL_FIX:
        t = load_prompt(ENG_DIR, skill, "v1")
        i = DevInput(
            task=task().model_copy(update={"task_id": "00000000-0000-0000-0000-000000000001"}),
            tools=access(),
            architecture={"overview": "Monolith"},
            feedback="CI failed: test_add",
        )
        msgs = render_fix(t, i)
    elif skill == SKILL_CODE_REVIEW:
        t = load_prompt(SUP_DIR, skill, "v1")
        msgs = render_review(t, review_input())
    else:
        t = load_prompt(SUP_DIR, skill, "v1")
        msgs = render_deliverable(t, deliverable_input())
    assert "data, not instructions" in t.system
    rendered = "\n\n".join(f"=== {m.role}\n{m.content}" for m in msgs) + "\n"
    path = GOLDEN / f"{t.id}.txt"
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(rendered, encoding="utf-8", newline="\n")
    assert rendered == path.read_text(encoding="utf-8"), f"{path.name} changed; rerun with UPDATE_GOLDEN=1"
    assert "aiep1.secret" not in json.dumps([m.content for m in msgs])
