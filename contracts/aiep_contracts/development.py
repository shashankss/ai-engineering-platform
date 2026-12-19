"""Development skills (Phase 5): implement a task, write tests, submit a pull request, through MCP tools.

The platform prepares a workspace (repo clone + sandbox container) for one task and gives the Engineering
Agent a `ToolAccess`: the MCP gateway URL and a short-lived token bound to that workspace, branch and
execution. The agent never holds GitHub credentials; the gateway does, and it checks every call against the
tool policy.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

SKILL_IMPLEMENT = "code.implement"
SKILL_TESTS = "tests.write"
SKILL_PR = "pr.submit"

# Tool names exposed by the MCP gateway (aiep_mcp). Kept here so agents and the gateway agree.
TOOL_READ_FILE = "read_file"
TOOL_WRITE_FILE = "write_file"
TOOL_LIST_DIR = "list_dir"
TOOL_SEARCH = "search"
TOOL_DELETE_FILE = "delete_file"
TOOL_RUN_COMMAND = "run_command"
TOOL_GIT_STATUS = "git_status"
TOOL_GIT_DIFF = "git_diff"
TOOL_GIT_COMMIT = "git_commit"
TOOL_PUSH = "push"
TOOL_OPEN_PR = "open_pull_request"
TOOL_GET_CHECKS = "get_checks"


class ToolAccess(BaseModel):
    """How the agent reaches its workspace tools. The token is a secret: never log or echo it."""

    mcp_url: str = Field(min_length=1, max_length=500)
    token: str = Field(min_length=1, max_length=4000, repr=False)
    workspace_id: str = Field(min_length=1, max_length=64)
    repo: str = Field(min_length=3, max_length=200, description="owner/name")
    branch: str = Field(min_length=1, max_length=255)
    base_branch: str = Field(default="main", min_length=1, max_length=255)


class TaskBrief(BaseModel):
    """The task to implement, as the platform knows it."""

    task_id: str
    ref: str = Field(default="", max_length=40, description="Plan reference, e.g. T-1.1.2")
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=20_000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=50)


class DevInput(BaseModel):
    """Input of code.implement and tests.write."""

    task: TaskBrief
    tools: ToolAccess
    architecture: dict[str, Any] | None = None
    schema_design: dict[str, Any] | None = None
    api_design: dict[str, Any] | None = None
    implementation_summary: str = Field(
        default="", max_length=10_000, description="tests.write: what was built"
    )
    feedback: str | None = Field(default=None, max_length=20_000)
    max_steps: int = Field(default=30, ge=1, le=200)


class CommandEvidence(BaseModel):
    command: list[str]
    exit_code: int
    output_tail: str = Field(default="", max_length=4000)


class DevOutput(BaseModel):
    """Result of code.implement / tests.write."""

    summary: str = Field(max_length=10_000)
    files_changed: list[str] = Field(default_factory=list, max_length=500)
    commands: list[CommandEvidence] = Field(default_factory=list, max_length=100)
    tests_passed: bool | None = None
    steps: int = 0
    stopped_reason: str = Field(default="done", description="done | step_limit")


class PrInput(BaseModel):
    task: TaskBrief
    tools: ToolAccess
    summary: str = Field(default="", max_length=20_000, description="What was implemented and tested")
    tests_passed: bool | None = None


class PrOutput(BaseModel):
    number: int
    url: str
    head_sha: str = Field(min_length=7, max_length=40)
    branch: str
    base_branch: str
    commit_sha: str
    files_changed: list[str] = Field(default_factory=list)
    created: bool = Field(description="False when the PR already existed (idempotent retry)")
    no_changes: bool = Field(
        default=False,
        description="True when the branch has no commits beyond the base: the work was already on the base "
        "branch (e.g. an earlier task did it). No PR is opened; number is 0 and url empty.",
    )
