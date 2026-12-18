"""Skill invocation payloads carried inside A2A messages.

The orchestrator sends one `DataPart` holding a `SkillRequest`. The agent answers with a completed task whose
artifact holds a `SkillResult` (or a failed task whose status message holds a `SkillFailure`). Both carry the
LLM usage of every call made, so the platform records costs even for failed attempts.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

SKILL_REQUEST_KEY = "skill_request"
SKILL_RESULT_KEY = "skill_result"
SKILL_FAILURE_KEY = "skill_failure"


class LLMUsage(BaseModel):
    """One LLM call as reported by an agent."""

    model: str
    provider: str | None = None
    generation_id: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0
    status: str = "ok"


class SkillConstraints(BaseModel):
    # The orchestrator passes what is left of the project budget; the agent stops calling the LLM past it.
    max_cost_usd: Decimal | None = Field(default=None, ge=0)
    max_output_tokens: int | None = Field(default=None, gt=0)


class ArtifactRef(BaseModel):
    artifact_id: uuid.UUID
    kind: str
    uri: str | None = None


class SkillRequest(BaseModel):
    skill: str
    project_id: uuid.UUID
    task_ref: uuid.UUID | None = None
    execution_id: uuid.UUID | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    constraints: SkillConstraints = Field(default_factory=SkillConstraints)
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)


class SkillResult(BaseModel):
    skill: str
    output: dict[str, Any]
    prompt_version: str | None = None
    usage: list[LLMUsage] = Field(default_factory=list)


class SkillFailure(BaseModel):
    skill: str
    error_class: str
    message: str
    retryable: bool = False
    usage: list[LLMUsage] = Field(default_factory=list)
