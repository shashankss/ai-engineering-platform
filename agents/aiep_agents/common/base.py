"""BaseAgent: skill registry, Agent Card, and metered skill execution.

A concrete agent registers skills (id, input model, handler). `execute()` validates the request, runs the
handler with a fresh `MeteredGateway`, and returns a `SkillResult` with the output and the usage of every LLM
call. Failures raise `SkillError` carrying the same usage, so the platform can cost failed attempts too.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

import structlog
from aiep_contracts.a2a import AgentCapabilities, AgentCard, AgentSkill
from aiep_contracts.skills import LLMUsage, SkillFailure, SkillRequest, SkillResult
from pydantic import BaseModel, ValidationError

from aiep_agents.common.llm.port import BudgetExceeded, LLMError, LLMGateway
from aiep_agents.common.metering import MeteredGateway

log = structlog.get_logger(__name__)


@dataclass
class SkillContext:
    request: SkillRequest
    llm: MeteredGateway
    model: str
    fallback_models: list[str]

    def max_tokens(self, default: int) -> int:
        cap = self.request.constraints.max_output_tokens
        return min(default, cap) if cap else default


@dataclass(frozen=True)
class SkillOutput:
    output: BaseModel
    prompt_version: str | None = None


Handler = Callable[[SkillContext, Any], Awaitable[SkillOutput]]


@dataclass(frozen=True)
class SkillSpec:
    id: str
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Handler
    tags: list[str] = field(default_factory=list)


class SkillError(Exception):
    def __init__(
        self, error_class: str, message: str, *, retryable: bool = False, usage: list[LLMUsage] | None = None
    ) -> None:
        super().__init__(message)
        self.failure = SkillFailure(
            skill="", error_class=error_class, message=message, retryable=retryable, usage=usage or []
        )


class BaseAgent:
    name: ClassVar[str]
    description: ClassVar[str]
    version: ClassVar[str] = "0.1.0"

    def __init__(self, gateway: LLMGateway, *, model: str, fallback_models: list[str] | None = None) -> None:
        self._gateway = gateway
        self.model = model
        self.fallback_models = fallback_models or []
        self._skills: dict[str, SkillSpec] = {}

    def register(self, spec: SkillSpec) -> None:
        if spec.id in self._skills:
            raise ValueError(f"skill {spec.id} registered twice")
        self._skills[spec.id] = spec

    @property
    def skills(self) -> dict[str, SkillSpec]:
        return dict(self._skills)

    def card(self, url: str) -> AgentCard:
        return AgentCard(
            name=self.name,
            description=self.description,
            url=url.rstrip("/") + "/a2a",
            version=self.version,
            capabilities=AgentCapabilities(streaming=False, push_notifications=False),
            skills=[
                AgentSkill(id=s.id, name=s.name, description=s.description, tags=s.tags)
                for s in self._skills.values()
            ],
            security_schemes={"bearer": {"type": "http", "scheme": "bearer"}},
            security=[{"bearer": []}],
        )

    async def execute(self, request: SkillRequest) -> SkillResult:
        spec = self._skills.get(request.skill)
        if spec is None:
            raise SkillError("UnknownSkill", f"{self.name} has no skill {request.skill!r}")
        try:
            inputs = spec.input_model.model_validate(request.inputs)
        except ValidationError as exc:
            raise SkillError(
                "InvalidInput", f"invalid inputs for {spec.id}: {exc.error_count()} errors"
            ) from exc
        meter = MeteredGateway(self._gateway, request.constraints.max_cost_usd)
        ctx = SkillContext(request, meter, self.model, self.fallback_models)
        bound = log.bind(skill=spec.id, project_id=str(request.project_id))
        try:
            out = await spec.handler(ctx, inputs)
        except BudgetExceeded as exc:
            raise SkillError("BudgetExceeded", str(exc), usage=meter.usage()) from exc
        except LLMError as exc:
            bound.warning(
                "skill_llm_error", error=type(exc).__name__, status=exc.status, calls=len(meter.calls)
            )
            raise SkillError(
                type(exc).__name__, str(exc), retryable=exc.retryable, usage=meter.usage()
            ) from exc
        bound.info(
            "skill_completed",
            calls=len(meter.calls),
            prompt_tokens=sum(c.prompt_tokens for c in meter.calls),
            completion_tokens=sum(c.completion_tokens for c in meter.calls),
            cost_usd=str(meter.spent),
        )
        return SkillResult(
            skill=spec.id,
            output=out.output.model_dump(mode="json"),
            prompt_version=out.prompt_version,
            usage=meter.usage(),
        )
