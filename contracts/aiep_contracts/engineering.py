"""Engineering Agent design skills (architecture, schema, API) and the Supervisor's architecture review.

Field descriptions are written for the model: these schemas are sent as the JSON Schema of the answer.
"""

from __future__ import annotations

from typing import Any, Literal

from aiep_contracts.supervisor import SRS
from pydantic import BaseModel, Field, model_validator

SKILL_ARCHITECTURE = "architecture.design"
SKILL_SCHEMA = "schema.design"
SKILL_API = "api.design"
SKILL_ARCH_VALIDATE = "architecture.validate"

Severity = Literal["low", "medium", "high", "critical"]


# --------------------------------------------------------------------------- architecture.design


class Component(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    responsibility: str = Field(min_length=1, max_length=2000)
    technology: str = Field(default="", max_length=300)
    interfaces: list[str] = Field(
        default_factory=list, max_length=20, description="APIs/events it exposes or uses"
    )


class DecisionRecord(BaseModel):
    """A short architecture decision record (ADR)."""

    id: str = Field(min_length=1, max_length=20, description="e.g. ADR-1")
    title: str = Field(min_length=1, max_length=200)
    decision: str = Field(min_length=1, max_length=2000)
    rationale: str = Field(min_length=1, max_length=2000)
    alternatives: list[str] = Field(default_factory=list, max_length=10)


class RequirementMapping(BaseModel):
    requirement_id: str = Field(min_length=1, max_length=20, description="FR-/NFR- id from the SRS")
    approach: str = Field(min_length=1, max_length=1000, description="How the design satisfies it")


class ArchitectureDesign(BaseModel):
    overview: str = Field(min_length=1, max_length=6000)
    style: str = Field(default="", max_length=300, description="e.g. modular monolith, microservices")
    components: list[Component] = Field(min_length=1, max_length=30)
    data_flows: list[str] = Field(default_factory=list, max_length=30)
    decisions: list[DecisionRecord] = Field(default_factory=list, max_length=20)
    deployment: str = Field(default="", max_length=4000)
    security: str = Field(default="", max_length=4000)
    risks: list[str] = Field(default_factory=list, max_length=30)
    requirement_mapping: list[RequirementMapping] = Field(default_factory=list, max_length=120)
    diagram_mermaid: str = Field(
        default="", max_length=8000, description="Mermaid flowchart of the components"
    )


# --------------------------------------------------------------------------- schema.design


class FieldSpec(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    type: str = Field(min_length=1, max_length=80)
    nullable: bool = False
    description: str = Field(default="", max_length=500)


class Entity(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=1000)
    fields: list[FieldSpec] = Field(min_length=1, max_length=60)
    relations: list[str] = Field(
        default_factory=list, max_length=20, description="e.g. 'Task.assignee_id -> User.id'"
    )


class SchemaDesign(BaseModel):
    entities: list[Entity] = Field(min_length=1, max_length=40)
    indexes: list[str] = Field(default_factory=list, max_length=60)
    notes: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def _unique(self) -> SchemaDesign:
        names = [e.name.lower() for e in self.entities]
        if len(names) != len(set(names)):
            raise ValueError("entity names must be unique")
        return self


# --------------------------------------------------------------------------- api.design

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


class Endpoint(BaseModel):
    method: HttpMethod
    path: str = Field(min_length=1, max_length=200, pattern=r"^/")
    summary: str = Field(min_length=1, max_length=300)
    request: str = Field(default="", max_length=2000, description="Body/params, briefly")
    response: str = Field(default="", max_length=2000, description="Success body and status")
    auth: str = Field(default="", max_length=200)
    requirement_ids: list[str] = Field(default_factory=list)


class ApiDesign(BaseModel):
    base_path: str = Field(default="/api/v1", max_length=100)
    auth_scheme: str = Field(default="", max_length=300)
    endpoints: list[Endpoint] = Field(min_length=1, max_length=80)
    error_format: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _unique(self) -> ApiDesign:
        keys = [(e.method, e.path) for e in self.endpoints]
        if len(keys) != len(set(keys)):
            raise ValueError("each method + path must appear once")
        return self


# --------------------------------------------------------------------------- inputs


class DesignInput(BaseModel):
    srs: SRS
    plan_summary: str = Field(default="", max_length=20_000)
    architecture: ArchitectureDesign | None = None  # given to schema/api design
    previous: dict[str, Any] | None = None  # the previous version of this design, when revising
    feedback: str | None = Field(default=None, max_length=20_000)  # Supervisor findings or reviewer comment


# ---------------------------------------------------------------------- architecture.validate (Supervisor)


class Finding(BaseModel):
    severity: Severity
    area: str = Field(min_length=1, max_length=120, description="architecture, schema, api, security, ...")
    description: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(default="", max_length=2000)


class ArchitectureReview(BaseModel):
    verdict: Literal["accept", "revise"]
    summary: str = Field(min_length=1, max_length=4000)
    findings: list[Finding] = Field(default_factory=list, max_length=40)
    requirement_coverage: dict[str, Literal["covered", "partial", "missing"]] = Field(
        default_factory=dict, description="FR/NFR id -> coverage"
    )

    @model_validator(mode="after")
    def _revise_needs_findings(self) -> ArchitectureReview:
        if self.verdict == "revise" and not self.findings:
            raise ValueError("a 'revise' verdict must list findings")
        return self


class ValidateInput(BaseModel):
    srs: SRS
    architecture: ArchitectureDesign
    schema_design: SchemaDesign | None = None
    api_design: ApiDesign | None = None
