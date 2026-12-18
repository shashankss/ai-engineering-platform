"""The Engineering agent: architecture, data model and API design (Phase 4).

Code, tests and pull requests (`code.implement`, `tests.write`, `pr.submit`) arrive in Phase 5 together with
the MCP tool servers and sandboxes. Like the Supervisor, design skills only return documents; the platform
stores them as artifacts and routes them through Supervisor review and human approval.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aiep_contracts.engineering import (
    SKILL_API,
    SKILL_ARCHITECTURE,
    SKILL_SCHEMA,
    ApiDesign,
    ArchitectureDesign,
    DesignInput,
    SchemaDesign,
)
from pydantic import BaseModel

from aiep_agents.common.base import BaseAgent, SkillContext, SkillOutput, SkillSpec
from aiep_agents.common.llm.port import ChatRequest, LLMGateway, Message
from aiep_agents.common.prompts import PromptTemplate, load_prompt, untrusted

PROMPTS_DIR = Path(__file__).parent / "prompts"
PROMPT_VERSIONS = {SKILL_ARCHITECTURE: "v1", SKILL_SCHEMA: "v1", SKILL_API: "v1"}
MAX_TOKENS = {SKILL_ARCHITECTURE: 10_000, SKILL_SCHEMA: 8_000, SKILL_API: 8_000}


def _json(value: BaseModel | dict[str, Any]) -> str:
    data = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    return json.dumps(data, ensure_ascii=False, indent=1)


def _revision(i: DesignInput) -> str:
    if i.previous is None and not i.feedback:
        return "This is the first version of the design."
    text = "This is a revision. Address the feedback.\n\n"
    if i.previous is not None:
        text += untrusted("previous_design", _json(i.previous)) + "\n\n"
    return text + untrusted("feedback", i.feedback or "(no comment given)")


def render_design(t: PromptTemplate, i: DesignInput) -> list[Message]:
    values = {"srs": untrusted("srs", _json(i.srs)), "revision": _revision(i)}
    if "plan" in t.placeholders():
        values["plan"] = untrusted("plan", i.plan_summary) if i.plan_summary else "No work plan is available."
    if "architecture" in t.placeholders():
        values["architecture"] = (
            untrusted("architecture", _json(i.architecture)) if i.architecture else "No architecture yet."
        )
    return t.render(**values)


class EngineeringAgent(BaseAgent):
    name = "engineering-agent"
    description = (
        "Designs the architecture, data model and API from an approved SRS. Implementation, tests and pull "
        "requests (via scoped MCP tools in sandboxes) arrive in Phase 5. Cannot approve anything."
    )
    version = "0.1.0"

    def __init__(self, gateway: LLMGateway, *, model: str, fallback_models: list[str] | None = None) -> None:
        super().__init__(gateway, model=model, fallback_models=fallback_models)
        self.prompts = {s: load_prompt(PROMPTS_DIR, s, v) for s, v in PROMPT_VERSIONS.items()}
        for skill, name, description, schema in (
            (
                SKILL_ARCHITECTURE,
                "Architecture design",
                "Components, ADRs, deployment, security, diagram.",
                ArchitectureDesign,
            ),
            (SKILL_SCHEMA, "Data model design", "Entities, fields, relations and indexes.", SchemaDesign),
            (SKILL_API, "API design", "REST endpoints with requirement traceability.", ApiDesign),
        ):
            self.register(
                SkillSpec(
                    skill, name, description, DesignInput, self._handler(skill, schema), tags=["design"]
                )
            )

    def _handler(self, skill: str, schema: type[BaseModel]) -> Any:
        async def handle(ctx: SkillContext, i: DesignInput) -> SkillOutput:
            req = ChatRequest(
                messages=render_design(self.prompts[skill], i),
                model=ctx.model,
                fallback_models=ctx.fallback_models,
                temperature=0.2,
                max_tokens=ctx.max_tokens(MAX_TOKENS[skill]),
            )
            out, _ = await ctx.llm.structured(req, schema)
            return SkillOutput(out, self.prompts[skill].id)

        return handle
