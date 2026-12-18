"""Fake A2A agents for workflow tests (unit tests only). Returns real A2A Task objects."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from aiep_contracts.a2a import (
    AgentCard,
    AgentSkill,
    Artifact,
    DataPart,
    Message,
    PushNotificationConfig,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from aiep_contracts.development import (
    SKILL_IMPLEMENT,
    SKILL_PR,
    SKILL_TESTS,
    CommandEvidence,
    DevOutput,
    PrOutput,
)
from aiep_contracts.engineering import (
    SKILL_API,
    SKILL_ARCH_VALIDATE,
    SKILL_ARCHITECTURE,
    SKILL_SCHEMA,
    ApiDesign,
    ArchitectureDesign,
    ArchitectureReview,
    Component,
    Endpoint,
    Entity,
    FieldSpec,
    SchemaDesign,
)
from aiep_contracts.quality import (
    SKILL_CODE_REVIEW,
    SKILL_DELIVERABLE,
    SKILL_FIX,
    CodeReview,
    DeliverableReport,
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
ENGINEERING_URL = "http://engineering-agent:8080"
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


def architecture(overview: str = "Modular monolith: FastAPI + PostgreSQL.") -> ArchitectureDesign:
    return ArchitectureDesign(
        overview=overview,
        components=[Component(name="api", responsibility="HTTP API", technology="FastAPI")],
        diagram_mermaid="flowchart LR\n  web --> api",
    )


def schema_design() -> SchemaDesign:
    return SchemaDesign(entities=[Entity(name="Task", fields=[FieldSpec(name="id", type="uuid")])])


def api_design() -> ApiDesign:
    return ApiDesign(
        endpoints=[Endpoint(method="POST", path="/tasks", summary="Create", requirement_ids=["FR-1"])]
    )


def review(verdict: str = "accept") -> ArchitectureReview:
    findings = [] if verdict == "accept" else [{"severity": "high", "area": "api", "description": "No auth"}]
    return ArchitectureReview.model_validate(
        {
            "verdict": verdict,
            "summary": "Reviewed.",
            "findings": findings,
            "requirement_coverage": {"FR-1": "covered"},
        }
    )


def implemented(summary: str = "Added the task model in app/models.py.") -> DevOutput:
    return DevOutput(
        summary=summary,
        files_changed=["app/models.py"],
        commands=[
            CommandEvidence(command=["python", "-m", "pytest", "-q"], exit_code=0, output_tail="2 passed")
        ],
        tests_passed=True,
        steps=5,
    )


def pr_output(request: SkillRequest, number: int = 1, sha: str = "a" * 40) -> PrOutput:
    tools = request.inputs["tools"]
    return PrOutput(
        number=number,
        url=f"https://github.com/{tools['repo']}/pull/{number}",
        head_sha=sha,
        branch=tools["branch"],
        base_branch=tools["base_branch"],
        commit_sha=sha,
        files_changed=["app/models.py", "tests/test_models.py"],
        created=True,
    )


def code_review(verdict: str = "approve", security: bool = False) -> CodeReview:
    findings: list[dict[str, Any]] = []
    if verdict == "request_changes":
        findings.append(
            {
                "severity": "high",
                "area": "correctness",
                "file": "app/models.py",
                "description": "No validation",
            }
        )
    if security:
        findings.append({"severity": "critical", "area": "security", "description": "Hard-coded secret"})
    return CodeReview.model_validate(
        {
            "verdict": verdict,
            "summary": "Reviewed.",
            "findings": findings,
            "acceptance_coverage": {"AC-1": "covered"},
        }
    )


def deliverable(verdict: str = "ready") -> DeliverableReport:
    return DeliverableReport.model_validate(
        {
            "verdict": verdict,
            "summary": "All must requirements delivered." if verdict == "ready" else "Gaps remain.",
            "requirement_coverage": {
                "FR-1": "covered",
                "FR-2": "covered" if verdict == "ready" else "missing",
            },
            "gaps": [] if verdict == "ready" else ["FR-2 is not delivered"],
            "release_notes": "## Release 1\n- Tasks",
        }
    )


Handler = Callable[[SkillRequest], dict[str, Any]]


def supervisor_card(url: str = SUPERVISOR_URL) -> AgentCard:
    return AgentCard(
        name="supervisor-agent",
        description="Fake Supervisor",
        url=url + "/a2a",
        version="0.1.0",
        skills=[
            AgentSkill(id=s, name=s)
            for s in (
                SKILL_ANALYZE,
                SKILL_SRS,
                SKILL_PLAN,
                SKILL_ARCH_VALIDATE,
                SKILL_CODE_REVIEW,
                SKILL_DELIVERABLE,
            )
        ],
    )


def engineering_card(url: str = ENGINEERING_URL) -> AgentCard:
    return AgentCard(
        name="engineering-agent",
        description="Fake Engineering",
        url=url + "/a2a",
        version="0.1.0",
        skills=[
            AgentSkill(id=s, name=s)
            for s in (
                SKILL_ARCHITECTURE,
                SKILL_SCHEMA,
                SKILL_API,
                SKILL_IMPLEMENT,
                SKILL_TESTS,
                SKILL_FIX,
                SKILL_PR,
            )
        ],
    )


@dataclass
class Pending:
    task_id: str
    request: SkillRequest
    push: PushNotificationConfig | None


class FakeAgentClient:
    def __init__(self) -> None:
        self.cards: dict[str, AgentCard] = {
            SUPERVISOR_URL: supervisor_card(),
            ENGINEERING_URL: engineering_card(),
        }
        self.handlers: dict[str, Handler] = {
            SKILL_ANALYZE: lambda r: analysis().model_dump(mode="json"),
            SKILL_SRS: lambda r: srs().model_dump(mode="json"),
            SKILL_PLAN: lambda r: work_plan().model_dump(mode="json"),
            SKILL_ARCHITECTURE: lambda r: architecture().model_dump(mode="json"),
            SKILL_SCHEMA: lambda r: schema_design().model_dump(mode="json"),
            SKILL_API: lambda r: api_design().model_dump(mode="json"),
            SKILL_ARCH_VALIDATE: lambda r: review().model_dump(mode="json"),
            SKILL_IMPLEMENT: lambda r: implemented().model_dump(mode="json"),
            SKILL_TESTS: lambda r: implemented("Added tests/test_models.py (2 tests).").model_dump(
                mode="json"
            ),
            SKILL_PR: lambda r: pr_output(r).model_dump(mode="json"),
            SKILL_FIX: lambda r: implemented("Fixed the failing assertion in app/models.py.").model_dump(
                mode="json"
            ),
            SKILL_CODE_REVIEW: lambda r: code_review().model_dump(mode="json"),
            SKILL_DELIVERABLE: lambda r: deliverable().model_dump(mode="json"),
        }
        self.requests: list[SkillRequest] = []
        self.sent_to: list[str] = []
        self.unreachable = False
        # async_mode: non-blocking sends stay "working" until the test delivers them (push callback).
        self.async_mode = False
        self.pending: list[Pending] = []
        self.forget = False  # tasks/get answers TaskNotFound (agent restarted)

    def calls(self, skill: str) -> list[SkillRequest]:
        return [r for r in self.requests if r.skill == skill]

    async def fetch_card(self, base_url: str) -> AgentCard:
        if base_url not in self.cards:
            raise AgentClientError(f"agent card at {base_url} unavailable")
        return self.cards[base_url]

    async def send(
        self,
        agent_url: str,
        request: SkillRequest,
        *,
        message_id: str,
        instruction: str = "",
        blocking: bool = True,
        push: PushNotificationConfig | None = None,
    ) -> Task:
        if self.unreachable:
            raise AgentClientError("agent unreachable (ConnectError)")
        self.requests.append(request)
        self.sent_to.append(agent_url)
        task_id = str(uuid.uuid4())
        if self.async_mode and not blocking:
            self.pending.append(Pending(task_id, request, push))
            return Task(
                id=task_id, context_id=str(request.project_id), status=TaskStatus(state=TaskState.WORKING)
            )
        return self.result(task_id, request)

    def result(self, task_id: str, request: SkillRequest) -> Task:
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
        if self.forget:
            raise AgentClientError("tasks/get failed: Task not found (-32001)", retryable=False)
        for p in self.pending:
            if p.task_id == task_id:
                return Task(
                    id=task_id,
                    context_id=str(p.request.project_id),
                    status=TaskStatus(state=TaskState.WORKING),
                )
        raise AgentClientError("tasks/get failed: Task not found (-32001)", retryable=False)

    def finish(self, task_id: str) -> Task:
        """What the agent would report once done (removes it from pending)."""
        p = next(p for p in self.pending if p.task_id == task_id)
        self.pending.remove(p)
        return self.result(task_id, p.request)

    async def aclose(self) -> None:
        return None
