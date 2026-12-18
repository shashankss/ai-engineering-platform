"""Test doubles for the LLM gateway (unit tests only)."""

from __future__ import annotations

from decimal import Decimal

from aiep_contracts.supervisor import (
    SRS,
    AcceptanceCriterion,
    PlanEpic,
    PlanStory,
    PlanTask,
    RequirementAnalysis,
    SRSRequirement,
    WorkPlan,
)
from pydantic import BaseModel

from aiep_agents.common.llm.port import ChatRequest, ChatResult, LLMError, T

FREE = "z-ai/glm-5.3:free"


def call(cost: str = "0", model: str = FREE) -> ChatResult:
    return ChatResult("{}", model, "Z.AI", "gen-x", 120, 80, Decimal(cost), 42)


class FakeGateway:
    """Returns a scripted object per schema name. An exception value is raised instead."""

    def __init__(self, outputs: dict[str, BaseModel | Exception], cost: str = "0") -> None:
        self.outputs = outputs
        self.cost = cost
        self.requests: list[ChatRequest] = []

    async def chat(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        return call(self.cost)

    async def structured(self, request: ChatRequest, schema: type[T]) -> tuple[T, list[ChatResult]]:
        self.requests.append(request)
        out = self.outputs[schema.__name__]
        if isinstance(out, Exception):
            if isinstance(out, LLMError):
                out.calls = [call(self.cost)]
            raise out
        assert isinstance(out, schema)
        return out, [call(self.cost)]


def analysis() -> RequirementAnalysis:
    return RequirementAnalysis(
        summary="A to-do app for small teams.",
        domain="productivity",
        actors=["team member"],
        key_features=["create tasks", "assign tasks"],
        ambiguities=["offline support?"],
        complexity="low",
    )


def srs() -> SRS:
    return SRS(
        title="Team To-do",
        summary="Shared task lists for small teams.",
        functional_requirements=[
            SRSRequirement(id="FR-1", statement="The system shall let a member create a task."),
            SRSRequirement(
                id="FR-2", statement="The system shall let a member assign a task.", priority="should"
            ),
        ],
        non_functional_requirements=[
            SRSRequirement(id="NFR-1", statement="The system shall respond within 300 ms.")
        ],
        acceptance_criteria=[
            AcceptanceCriterion(
                id="AC-1",
                given="a member",
                when="they add a task",
                then="it is listed",
                requirement_ids=["FR-1"],
            ),
            AcceptanceCriterion(
                id="AC-2",
                given="a task",
                when="it is assigned",
                then="the assignee sees it",
                requirement_ids=["FR-2"],
            ),
        ],
        assumptions=["Web only"],
    )


def plan() -> WorkPlan:
    return WorkPlan(
        summary="Two epics.",
        epics=[
            PlanEpic(
                ref="E-1",
                title="Task management",
                stories=[
                    PlanStory(
                        ref="S-1.1",
                        title="Create tasks",
                        acceptance_criteria=["AC-1"],
                        tasks=[
                            PlanTask(ref="T-1.1.1", title="Design task schema", skill="schema.design"),
                            PlanTask(ref="T-1.1.2", title="Task API", depends_on=["T-1.1.1"]),
                        ],
                    )
                ],
            ),
            PlanEpic(
                ref="E-2",
                title="Assignment",
                depends_on=["E-1"],
                stories=[PlanStory(ref="S-2.1", title="Assign tasks", acceptance_criteria=["AC-2"])],
            ),
        ],
    )
