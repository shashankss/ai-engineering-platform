"""The Supervisor agent: requirement analysis, SRS and work-plan generation.

The Supervisor only *decides*: it returns structured documents. The platform's workflow writes them to the
artifact store and OpenProject and asks humans for approval. It has no tools and no repository access.
"""

from __future__ import annotations

import json
from pathlib import Path

from aiep_contracts.engineering import SKILL_ARCH_VALIDATE, ArchitectureReview, ValidateInput
from aiep_contracts.supervisor import (
    SKILL_ANALYZE,
    SKILL_PLAN,
    SKILL_SRS,
    SRS,
    AnalyzeInput,
    PlanInput,
    RequirementAnalysis,
    SRSInput,
    WorkPlan,
)
from pydantic import BaseModel

from aiep_agents.common.base import BaseAgent, SkillContext, SkillOutput, SkillSpec
from aiep_agents.common.llm.port import ChatRequest, LLMGateway, Message
from aiep_agents.common.prompts import PromptTemplate, load_prompt, untrusted

PROMPTS_DIR = Path(__file__).parent / "prompts"
PROMPT_VERSIONS = {SKILL_ANALYZE: "v1", SKILL_SRS: "v1", SKILL_PLAN: "v1", SKILL_ARCH_VALIDATE: "v1"}
MAX_TOKENS = {SKILL_ANALYZE: 2_000, SKILL_SRS: 8_000, SKILL_PLAN: 8_000, SKILL_ARCH_VALIDATE: 4_000}


def _json(model: BaseModel) -> str:
    return json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=1)


def render_analyze(t: PromptTemplate, i: AnalyzeInput) -> list[Message]:
    return t.render(requirement=untrusted("requirement", i.requirement_text))


def render_srs(t: PromptTemplate, i: SRSInput) -> list[Message]:
    analysis = untrusted("analysis", _json(i.analysis)) if i.analysis else "No prior analysis is available."
    if i.previous_srs is not None or i.reviewer_feedback:
        revision = "This is a revision. A reviewer asked for changes to the previous SRS.\n\n"
        if i.previous_srs is not None:
            revision += untrusted("previous_srs", _json(i.previous_srs)) + "\n\n"
        revision += untrusted("reviewer_feedback", i.reviewer_feedback or "(no comment given)")
    else:
        revision = "This is the first version of the SRS."
    return t.render(
        requirement=untrusted("requirement", i.requirement_text), analysis=analysis, revision=revision
    )


def render_plan(t: PromptTemplate, i: PlanInput) -> list[Message]:
    return t.render(srs=untrusted("srs", _json(i.srs)))


def render_validate(t: PromptTemplate, i: ValidateInput) -> list[Message]:
    return t.render(
        srs=untrusted("srs", _json(i.srs)),
        architecture=untrusted("architecture", _json(i.architecture)),
        schema_design=untrusted("schema_design", _json(i.schema_design))
        if i.schema_design
        else "No data model.",
        api_design=untrusted("api_design", _json(i.api_design)) if i.api_design else "No API design.",
    )


class SupervisorAgent(BaseAgent):
    name = "supervisor-agent"
    description = (
        "Analyses requirements, writes the SRS with acceptance criteria, decomposes it into epics, stories "
        "and tasks, and reviews the Engineering Agent's designs. Has no tool or repository access."
    )
    version = "0.1.0"

    def __init__(self, gateway: LLMGateway, *, model: str, fallback_models: list[str] | None = None) -> None:
        super().__init__(gateway, model=model, fallback_models=fallback_models)
        self.prompts = {s: load_prompt(PROMPTS_DIR, s, v) for s, v in PROMPT_VERSIONS.items()}
        self.register(
            SkillSpec(
                SKILL_ANALYZE,
                "Analyse requirement",
                "Summarise a raw requirement: actors, features, constraints, ambiguities, risks.",
                AnalyzeInput,
                self._analyze,
                tags=["requirements"],
            )
        )
        self.register(
            SkillSpec(
                SKILL_SRS,
                "Generate SRS",
                "Write a Software Requirements Specification with Given/When/Then acceptance criteria. "
                "Accepts reviewer feedback for revisions.",
                SRSInput,
                self._srs,
                tags=["requirements", "specification"],
            )
        )
        self.register(
            SkillSpec(
                SKILL_PLAN,
                "Decompose plan",
                "Break an SRS into epics, stories and tasks with dependencies.",
                PlanInput,
                self._plan,
                tags=["planning"],
            )
        )
        self.register(
            SkillSpec(
                SKILL_ARCH_VALIDATE,
                "Validate architecture",
                "Review an architecture, data model and API against the SRS; accept or ask for revisions.",
                ValidateInput,
                self._validate,
                tags=["review", "architecture"],
            )
        )

    async def _ask[T: BaseModel](
        self, ctx: SkillContext, skill: str, messages: list[Message], schema: type[T]
    ) -> SkillOutput:
        req = ChatRequest(
            messages=messages,
            model=ctx.model,
            fallback_models=ctx.fallback_models,
            temperature=0.2,
            max_tokens=ctx.max_tokens(MAX_TOKENS[skill]),
        )
        out, _ = await ctx.llm.structured(req, schema)
        return SkillOutput(out, self.prompts[skill].id)

    async def _analyze(self, ctx: SkillContext, i: AnalyzeInput) -> SkillOutput:
        return await self._ask(
            ctx, SKILL_ANALYZE, render_analyze(self.prompts[SKILL_ANALYZE], i), RequirementAnalysis
        )

    async def _srs(self, ctx: SkillContext, i: SRSInput) -> SkillOutput:
        return await self._ask(ctx, SKILL_SRS, render_srs(self.prompts[SKILL_SRS], i), SRS)

    async def _plan(self, ctx: SkillContext, i: PlanInput) -> SkillOutput:
        return await self._ask(ctx, SKILL_PLAN, render_plan(self.prompts[SKILL_PLAN], i), WorkPlan)

    async def _validate(self, ctx: SkillContext, i: ValidateInput) -> SkillOutput:
        return await self._ask(
            ctx,
            SKILL_ARCH_VALIDATE,
            render_validate(self.prompts[SKILL_ARCH_VALIDATE], i),
            ArchitectureReview,
        )
