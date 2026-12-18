"""Fake A2A agents for workflow tests (unit tests only). Returns real A2A Task objects."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from aiep_contracts.a2a import (
    AgentCard,
    AgentSkill,
    Artifact,
    DataPart,
    Message,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from aiep_contracts.skills import (
    SKILL_FAILURE_KEY,
    SKILL_RESULT_KEY,
    LLMUsage,
    SkillFailure,
    SkillRequest,
    SkillResult,
)
from aiep_contracts.supervisor import (
    SKILL_ANALYZE,
    SKILL_PLAN,
    SKILL_SRS,
    SRS,
    AcceptanceCriterion,
    PlanEpic,
    PlanStory,
    PlanTask,
    RequirementAnalysis,
    SRSRequirement,
    WorkPlan,
)

from app.integrations.a2a.port import AgentClientError

SUPERVISOR_URL = "http://supervisor-agent:8080"
FREE = "z-ai/glm-5.3:free"


class Fail(Exception):
    """Raise from a handler to make the fake agent return a failed task."""

    def __init__(self, error_class: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.failure = SkillFailure(
            skill="", error_class=error_class, message=message, retryable=retryable, usage=[usage()]
        )


def usage(cost: str = "0") -> LLMUsage:
    return LLMUsage(
        model=FREE,
        provider="Z.AI",
        generation_id=f"gen-{uuid.uuid4().hex[:6]}",
        prompt_tokens=300,
        completion_tokens=200,
        cost_usd=Decimal(cost),
        latency_ms=1200,
    )


def analysis() -> RequirementAnalysis:
    return RequirementAnalysis(summary="A to-do app for small teams.", actors=["member"], complexity="low")


def srs(title: str = "Team To-do") -> SRS:
    return SRS(
        title=title,
        summary="Shared task lists.",
        functional_requirements=[
            SRSRequirement(id="FR-1", statement="The system shall let a member create a task."),
            SRSRequirement(id="FR-2", statement="The system shall let a member assign a task."),
        ],
        acceptance_criteria=[
            AcceptanceCriterion(
                id="AC-1", given="a member", when="adding", then="listed", requirement_ids=["FR-1"]
            ),
            AcceptanceCriterion(
                id="AC-2", given="a task", when="assigning", then="shown", requirement_ids=["FR-2"]
            ),
        ],
    )


def work_plan() -> WorkPlan:
    return WorkPlan(
        epics=[
            PlanEpic(
                ref="E-1",
                title="Tasks",
                stories=[
                    PlanStory(
                        ref="S-1.1",
                        title="Create tasks",
                        acceptance_criteria=["AC-1"],
                        tasks=[
                            PlanTask(
                                ref="T-1.1.1", title="Task schema", skill="schema.design", estimate_hours=4
                            ),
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
        ]
    )


Handler = Callable[[SkillRequest], dict[str, Any]]


def supervisor_card(url: str = SUPERVISOR_URL) -> AgentCard:
    return AgentCard(
        name="supervisor-agent",
        description="Fake Supervisor",
        url=url + "/a2a",
        version="0.1.0",
        skills=[AgentSkill(id=s, name=s) for s in (SKILL_ANALYZE, SKILL_SRS, SKILL_PLAN)],
    )


class FakeAgentClient:
    def __init__(self) -> None:
        self.cards: dict[str, AgentCard] = {SUPERVISOR_URL: supervisor_card()}
        self.handlers: dict[str, Handler] = {
            SKILL_ANALYZE: lambda r: analysis().model_dump(mode="json"),
            SKILL_SRS: lambda r: srs().model_dump(mode="json"),
            SKILL_PLAN: lambda r: work_plan().model_dump(mode="json"),
        }
        self.requests: list[SkillRequest] = []
        self.unreachable = False

    def calls(self, skill: str) -> list[SkillRequest]:
        return [r for r in self.requests if r.skill == skill]

    async def fetch_card(self, base_url: str) -> AgentCard:
        if base_url not in self.cards:
            raise AgentClientError(f"agent card at {base_url} unavailable")
        return self.cards[base_url]

    async def send(
        self, agent_url: str, request: SkillRequest, *, message_id: str, instruction: str = ""
    ) -> Task:
        if self.unreachable:
            raise AgentClientError("agent unreachable (ConnectError)")
        self.requests.append(request)
        task_id = str(uuid.uuid4())
        try:
            output = self.handlers[request.skill](request)
        except Fail as f:
            failure = f.failure.model_copy(update={"skill": request.skill})
            msg = Message(
                message_id=str(uuid.uuid4()),
                role="agent",
                parts=[
                    TextPart(text=failure.message),
                    DataPart(data={SKILL_FAILURE_KEY: failure.model_dump(mode="json")}),
                ],
            )
            return Task(
                id=task_id,
                context_id=str(request.project_id),
                status=TaskStatus(state=TaskState.FAILED, message=msg),
            )
        result = SkillResult(
            skill=request.skill, output=output, prompt_version=f"{request.skill}@v1", usage=[usage()]
        )
        return Task(
            id=task_id,
            context_id=str(request.project_id),
            status=TaskStatus(state=TaskState.COMPLETED),
            artifacts=[
                Artifact(
                    artifact_id=str(uuid.uuid4()),
                    parts=[DataPart(data={SKILL_RESULT_KEY: result.model_dump(mode="json")})],
                )
            ],
        )

    async def get_task(self, agent_url: str, task_id: str) -> Task:
        raise AgentClientError("not supported by the fake", retryable=False)

    async def aclose(self) -> None:
        return None
