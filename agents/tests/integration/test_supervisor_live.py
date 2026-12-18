"""Real Supervisor skills on the configured free OpenRouter models: analysis → SRS → plan, schema-validated.

OPENROUTER_TEST_API_KEY=... pytest -m integration -k supervisor -s   (free models: costs nothing, may be slow)
"""

from __future__ import annotations

import os
import uuid

import pytest
from aiep_contracts.skills import SkillRequest
from aiep_contracts.supervisor import SKILL_ANALYZE, SKILL_PLAN, SKILL_SRS, SRS, WorkPlan

from aiep_agents.common.config import AgentSettings
from aiep_agents.common.llm.openrouter import OpenRouterGateway
from aiep_agents.supervisor.agent import SupervisorAgent

KEY = os.environ.get("OPENROUTER_TEST_API_KEY")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not KEY, reason="OPENROUTER_TEST_API_KEY not set"),
]

REQUIREMENT = (
    "Build a web to-do application for small teams. Members create tasks with a title, description and due "
    "date. Team leads assign tasks to members. Everyone sees a 'due this week' view. Use a REST API."
)


async def test_supervisor_skills_end_to_end() -> None:
    assert KEY
    s = AgentSettings()
    gw = OpenRouterGateway(KEY, base_url=s.openrouter_base_url, allow_paid=False, timeout=300)
    agent = SupervisorAgent(gw, model=s.supervisor_model, fallback_models=s.supervisor_fallbacks)
    pid = uuid.uuid4()
    try:
        analysis = await agent.execute(
            SkillRequest(skill=SKILL_ANALYZE, project_id=pid, inputs={"requirement_text": REQUIREMENT})
        )
        srs = await agent.execute(
            SkillRequest(
                skill=SKILL_SRS,
                project_id=pid,
                inputs={"requirement_text": REQUIREMENT, "analysis": analysis.output},
            )
        )
        plan = await agent.execute(SkillRequest(skill=SKILL_PLAN, project_id=pid, inputs={"srs": srs.output}))
    finally:
        await gw.aclose()
    doc = SRS.model_validate(srs.output)
    wp = WorkPlan.model_validate(plan.output)
    assert len(doc.functional_requirements) >= 3
    assert doc.acceptance_criteria
    assert len(wp.items()) >= 3
    for r in (analysis, srs, plan):
        assert all(u.cost_usd == 0 for u in r.usage)  # free models only
        print(r.skill, [(u.model, u.prompt_tokens, u.completion_tokens, u.latency_ms) for u in r.usage])
    print("SRS:", doc.title, len(doc.functional_requirements), "FRs;", "plan items:", len(wp.items()))
