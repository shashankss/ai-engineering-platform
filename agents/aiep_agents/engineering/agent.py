"""The Engineering agent: architecture, data model and API design (Phase 4); code, tests and pull requests
through scoped MCP tools in a sandboxed workspace (Phase 5).

Design skills only return documents; the platform stores them as artifacts and routes them through Supervisor
review and human approval. Development skills work in the task's workspace through the MCP gateway with a
per-execution token; the agent never holds repository credentials and has no merge tool.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from aiep_contracts.development import (
    SKILL_IMPLEMENT,
    SKILL_PR,
    SKILL_TESTS,
    DevInput,
    PrInput,
    PrOutput,
)
from aiep_contracts.engineering import (
    SKILL_API,
    SKILL_ARCHITECTURE,
    SKILL_SCHEMA,
    ApiDesign,
    ArchitectureDesign,
    DesignInput,
    SchemaDesign,
)
from aiep_contracts.quality import SKILL_FIX
from pydantic import BaseModel

from aiep_agents.common.base import BaseAgent, SkillContext, SkillError, SkillOutput, SkillSpec
from aiep_agents.common.llm.port import ChatRequest, LLMGateway, Message
from aiep_agents.common.prompts import PromptTemplate, load_prompt, untrusted
from aiep_agents.common.tools import ToolConnector, ToolsUnavailable, mcp_tools
from aiep_agents.engineering.dev import (
    WORK_TOOLS,
    dev_output,
    render_fix,
    render_implement,
    render_tests,
    submit_pr,
    tool_loop,
)

PROMPTS_DIR = Path(__file__).parent / "prompts"
PROMPT_VERSIONS = {
    SKILL_ARCHITECTURE: "v1",
    SKILL_SCHEMA: "v1",
    SKILL_API: "v1",
    SKILL_IMPLEMENT: "v1",
    SKILL_TESTS: "v1",
    SKILL_FIX: "v1",
}
MAX_TOKENS = {
    SKILL_ARCHITECTURE: 10_000,
    SKILL_SCHEMA: 8_000,
    SKILL_API: 8_000,
    SKILL_IMPLEMENT: 8_000,
    SKILL_TESTS: 8_000,
    SKILL_FIX: 8_000,
}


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
        "Designs the architecture, data model and API from an approved SRS; implements tasks, writes tests "
        "and opens pull requests through scoped MCP tools in a sandboxed workspace. Cannot approve or merge."
    )
    version = "0.2.0"

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        model: str,
        fallback_models: list[str] | None = None,
        tools: ToolConnector = mcp_tools,
    ) -> None:
        super().__init__(gateway, model=model, fallback_models=fallback_models)
        self.tools = tools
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

        for skill, name, description, input_model, handler in (
            (
                SKILL_IMPLEMENT,
                "Implement task",
                "Implements one task in its workspace.",
                DevInput,
                self._implement,
            ),
            (
                SKILL_TESTS,
                "Write tests",
                "Writes and runs tests for the task in its workspace.",
                DevInput,
                self._tests,
            ),
            (
                SKILL_FIX,
                "Fix",
                "Fixes CI failures or review findings on the task branch.",
                DevInput,
                self._fix,
            ),
            (
                SKILL_PR,
                "Submit pull request",
                "Commits, pushes the task branch and opens the PR.",
                PrInput,
                self._pr,
            ),
        ):
            self.register(
                SkillSpec(skill, name, description, input_model, handler, tags=["development", "mcp"])
            )

    async def _loop(self, ctx: SkillContext, i: DevInput, skill: str, messages: list[Message]) -> SkillOutput:
        try:
            async with self.tools(i.tools) as tools:
                result = await tool_loop(
                    ctx,
                    tools,
                    messages,
                    allowed=WORK_TOOLS,
                    max_steps=i.max_steps,
                    max_tokens=ctx.max_tokens(MAX_TOKENS[skill]),
                )
        except ToolsUnavailable as exc:
            raise SkillError("ToolsUnavailable", str(exc), retryable=True, usage=ctx.llm.usage()) from exc
        return SkillOutput(dev_output(result), self.prompts[skill].id)

    async def _implement(self, ctx: SkillContext, i: DevInput) -> SkillOutput:
        return await self._loop(ctx, i, SKILL_IMPLEMENT, render_implement(self.prompts[SKILL_IMPLEMENT], i))

    async def _fix(self, ctx: SkillContext, i: DevInput) -> SkillOutput:
        return await self._loop(ctx, i, SKILL_FIX, render_fix(self.prompts[SKILL_FIX], i))

    async def _tests(self, ctx: SkillContext, i: DevInput) -> SkillOutput:
        return await self._loop(ctx, i, SKILL_TESTS, render_tests(self.prompts[SKILL_TESTS], i))

    async def _pr(self, ctx: SkillContext, i: PrInput) -> SkillOutput:
        try:
            async with self.tools(i.tools) as tools:
                out: PrOutput = await submit_pr(tools, i)
        except ToolsUnavailable as exc:
            raise SkillError("ToolsUnavailable", str(exc), retryable=True) from exc
        return SkillOutput(out)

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
