"""QA and governance skills (Phase 6): the Engineering Agent's `code.fix`, and the Supervisor's `code.review`
(a PR against the task's acceptance criteria) and `deliverable.validate` (the finished work against the SRS).

The Supervisor gets the PR diff from the platform as data; it never has repository access.
Field descriptions are written for the model: these schemas are sent as the JSON Schema of the answer.
"""

from __future__ import annotations

from typing import Any, Literal

from aiep_contracts.development import TaskBrief
from aiep_contracts.engineering import Severity
from pydantic import BaseModel, Field, model_validator

SKILL_FIX = "code.fix"  # input/output: development.DevInput / DevOutput (feedback = what failed)
SKILL_CODE_REVIEW = "code.review"
SKILL_DELIVERABLE = "deliverable.validate"

Coverage = Literal["covered", "partial", "missing"]


# --------------------------------------------------------------------------- code.review


class ChangedFile(BaseModel):
    filename: str = Field(max_length=500)
    status: str = Field(default="modified", max_length=20)
    additions: int = 0
    deletions: int = 0
    patch: str = Field(default="", max_length=40_000, description="unified diff (may be truncated)")


class CodeReviewInput(BaseModel):
    task: TaskBrief
    pr_title: str = Field(default="", max_length=300)
    pr_url: str = Field(default="", max_length=500)
    files: list[ChangedFile] = Field(default_factory=list, max_length=300)
    ci: dict[str, Any] = Field(default_factory=dict, description="CI status, total and failed checks")
    tests_summary: str = Field(default="", max_length=10_000)
    implementation_summary: str = Field(default="", max_length=10_000)


class ReviewFinding(BaseModel):
    severity: Severity
    area: str = Field(
        min_length=1, max_length=120, description="correctness, tests, security, maintainability, ..."
    )
    file: str = Field(default="", max_length=500)
    description: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(default="", max_length=2000)


class CodeReview(BaseModel):
    verdict: Literal["approve", "request_changes"]
    summary: str = Field(min_length=1, max_length=4000)
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=40)
    acceptance_coverage: dict[str, Coverage] = Field(
        default_factory=dict, description="acceptance criterion id (e.g. AC-1) -> coverage by this change"
    )

    @model_validator(mode="after")
    def _changes_need_findings(self) -> CodeReview:
        if self.verdict == "request_changes" and not self.findings:
            raise ValueError("a 'request_changes' verdict must list findings")
        return self

    def security_blockers(self) -> list[ReviewFinding]:
        return [
            f for f in self.findings if f.area.lower() == "security" and f.severity in ("high", "critical")
        ]


# --------------------------------------------------------------------------- deliverable.validate


class DeliveredTask(BaseModel):
    ref: str = Field(default="", max_length=40)
    title: str = Field(max_length=255)
    status: str = Field(max_length=32)
    pr_url: str | None = Field(default=None, max_length=500)
    ci_status: str | None = Field(default=None, max_length=32)
    review_verdict: str | None = Field(default=None, max_length=32)


class DeliverableInput(BaseModel):
    srs: dict[str, Any]
    tasks: list[DeliveredTask] = Field(max_length=500)
    repository: str = Field(default="", max_length=200)


class DeliverableReport(BaseModel):
    verdict: Literal["ready", "not_ready"]
    summary: str = Field(min_length=1, max_length=4000)
    requirement_coverage: dict[str, Coverage] = Field(
        default_factory=dict, description="SRS requirement id (FR-/NFR-) -> coverage by the delivered tasks"
    )
    gaps: list[str] = Field(default_factory=list, max_length=50)
    release_notes: str = Field(default="", max_length=10_000, description="Markdown release notes")

    @model_validator(mode="after")
    def _not_ready_needs_gaps(self) -> DeliverableReport:
        if self.verdict == "not_ready" and not self.gaps:
            raise ValueError("a 'not_ready' verdict must list gaps")
        return self
