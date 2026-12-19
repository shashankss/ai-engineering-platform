"""Structured outputs of the Supervisor skills and their inputs.

These are also the JSON Schemas sent to the model, so field descriptions are written for the model.
Validators enforce what the platform relies on (unique ids, resolvable references, bounded size); a
validation error triggers the gateway's repair round trip.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

SKILL_ANALYZE = "requirements.analyze"
SKILL_SRS = "srs.generate"
SKILL_PLAN = "plan.decompose"

MAX_EPICS = 8
MAX_PLAN_ITEMS = 60

Priority = Literal["low", "normal", "high", "critical"]
MoSCoW = Literal["must", "should", "could", "wont"]
Complexity = Literal["low", "medium", "high"]


# --------------------------------------------------------------------------- requirements.analyze


class RequirementAnalysis(BaseModel):
    summary: str = Field(min_length=1, max_length=2000, description="Two to five sentences.")
    domain: str = Field(default="", max_length=200)
    actors: list[str] = Field(default_factory=list, max_length=20, description="User roles and systems.")
    key_features: list[str] = Field(default_factory=list, max_length=40)
    constraints: list[str] = Field(default_factory=list, max_length=30)
    ambiguities: list[str] = Field(
        default_factory=list, max_length=30, description="Unclear or missing points to resolve."
    )
    risks: list[str] = Field(default_factory=list, max_length=30)
    complexity: Complexity = "medium"


class AnalyzeInput(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=50_000)


# --------------------------------------------------------------------------- srs.generate


class SRSRequirement(BaseModel):
    id: str = Field(min_length=1, max_length=20, description="e.g. FR-1 or NFR-1")
    statement: str = Field(min_length=1, max_length=2000)
    priority: MoSCoW = "must"
    rationale: str | None = Field(default=None, max_length=1000)


class AcceptanceCriterion(BaseModel):
    id: str = Field(min_length=1, max_length=20, description="e.g. AC-1")
    given: str = Field(min_length=1, max_length=1000)
    when: str = Field(min_length=1, max_length=1000)
    then: str = Field(min_length=1, max_length=1000)
    requirement_ids: list[str] = Field(default_factory=list, description="FR/NFR ids this criterion verifies")


class SRS(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=4000)
    scope: str = Field(default="", max_length=4000)
    functional_requirements: list[SRSRequirement] = Field(min_length=1, max_length=80)
    non_functional_requirements: list[SRSRequirement] = Field(default_factory=list, max_length=40)
    acceptance_criteria: list[AcceptanceCriterion] = Field(min_length=1, max_length=120)
    assumptions: list[str] = Field(default_factory=list, max_length=40)
    out_of_scope: list[str] = Field(default_factory=list, max_length=40)
    open_questions: list[str] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def _ids(self) -> SRS:
        req_ids = [r.id for r in [*self.functional_requirements, *self.non_functional_requirements]]
        if len(req_ids) != len(set(req_ids)):
            raise ValueError("requirement ids must be unique")
        ac_ids = [a.id for a in self.acceptance_criteria]
        if len(ac_ids) != len(set(ac_ids)):
            raise ValueError("acceptance criterion ids must be unique")
        known = set(req_ids)
        for ac in self.acceptance_criteria:
            unknown = [r for r in ac.requirement_ids if r not in known]
            if unknown:
                raise ValueError(f"{ac.id} references unknown requirement ids {unknown}")
        return self


class SRSInput(BaseModel):
    requirement_text: str = Field(min_length=1, max_length=50_000)
    analysis: RequirementAnalysis | None = None
    previous_srs: SRS | None = None
    reviewer_feedback: str | None = Field(default=None, max_length=10_000)


# --------------------------------------------------------------------------- plan.decompose


class PlanTask(BaseModel):
    ref: str = Field(min_length=1, max_length=40, description="Unique short id, e.g. T-1.2.1")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    priority: Priority = "normal"
    skill: str = Field(default="code.implement", max_length=60, description="Engineering skill that does it")
    estimate_hours: float | None = Field(default=None, ge=0, le=400)
    depends_on: list[str] = Field(default_factory=list, description="refs of items that must finish first")
    acceptance_criteria: list[str] = Field(default_factory=list, description="AC ids this task satisfies")


class PlanStory(BaseModel):
    ref: str = Field(min_length=1, max_length=40, description="Unique short id, e.g. S-1.2")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    priority: Priority = "normal"
    depends_on: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    tasks: list[PlanTask] = Field(
        default_factory=list,
        max_length=15,
        description="The concrete tasks that implement this story (the Engineering agent builds tasks)",
    )


class PlanEpic(BaseModel):
    ref: str = Field(min_length=1, max_length=40, description="Unique short id, e.g. E-1")
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    priority: Priority = "normal"
    depends_on: list[str] = Field(default_factory=list)
    stories: list[PlanStory] = Field(
        default_factory=list, max_length=12, description="The user stories of this epic, each with its tasks"
    )


class WorkPlan(BaseModel):
    summary: str = Field(default="", max_length=4000)
    epics: list[PlanEpic] = Field(min_length=1, max_length=MAX_EPICS)

    def items(self) -> list[tuple[str, PlanEpic | PlanStory | PlanTask, str | None]]:
        """Every item as (kind, item, parent_ref), parents before children."""
        out: list[tuple[str, PlanEpic | PlanStory | PlanTask, str | None]] = []
        for e in self.epics:
            out.append(("epic", e, None))
            for s in e.stories:
                out.append(("story", s, e.ref))
                for t in s.tasks:
                    out.append(("task", t, s.ref))
        return out

    @model_validator(mode="after")
    def _consistent(self) -> WorkPlan:
        items = self.items()
        if not any(kind == "task" for kind, _, _ in items):
            # Development only builds tasks: an epics-only plan would finish without any code.
            raise ValueError(
                "the plan has no tasks: give each epic one or more stories, and each story the concrete "
                "tasks that implement it (development builds only tasks)"
            )
        if len(items) > MAX_PLAN_ITEMS:
            raise ValueError(f"plan has {len(items)} items; keep it to at most {MAX_PLAN_ITEMS}")
        refs = [i.ref for _, i, _ in items]
        dupes = sorted({r for r in refs if refs.count(r) > 1})
        if dupes:
            raise ValueError(f"duplicate refs: {dupes}")
        parent = {i.ref: p for _, i, p in items}

        def ancestors(ref: str) -> set[str]:
            out: set[str] = set()
            p = parent.get(ref)
            while p is not None:
                out.add(p)
                p = parent.get(p)
            return out

        graph: dict[str, list[str]] = {}
        for _, item, _ in items:
            for dep in item.depends_on:
                if dep not in parent:
                    raise ValueError(f"{item.ref} depends on unknown ref {dep!r}")
                if dep == item.ref:
                    raise ValueError(f"{item.ref} depends on itself")
                if dep in ancestors(item.ref) or item.ref in ancestors(dep):
                    raise ValueError(
                        f"{item.ref} depends on its own parent or child {dep}; hierarchy already orders them"
                    )
            graph[item.ref] = list(item.depends_on)
        _assert_acyclic(graph)
        return self


def _assert_acyclic(graph: dict[str, list[str]]) -> None:
    WHITE, GREY, BLACK = 0, 1, 2
    color = dict.fromkeys(graph, WHITE)

    def visit(node: str, path: list[str]) -> None:
        color[node] = GREY
        for nxt in graph.get(node, []):
            if color.get(nxt) == GREY:
                raise ValueError(f"dependency cycle: {' -> '.join([*path, node, nxt])}")
            if color.get(nxt) == WHITE:
                visit(nxt, [*path, node])
        color[node] = BLACK

    for n in graph:
        if color[n] == WHITE:
            visit(n, [])


class PlanInput(BaseModel):
    srs: SRS
    requirement_text: str | None = Field(default=None, max_length=50_000)
