"""Development skills (Phase 5): code.implement and tests.write (LLM tool loops over the MCP workspace tools)
and pr.submit (deterministic: commit, push, open the pull request).

The loop is bounded (max_steps), offers only the tools the skill needs, feeds tool results back as data, and
records what it observed (files written, commands and exit codes) so the platform gets evidence, not just the
model's word.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import structlog
from aiep_contracts import development as dev
from aiep_contracts.development import CommandEvidence, DevInput, DevOutput, PrInput, PrOutput, TaskBrief

from aiep_agents.common.base import SkillContext, SkillError
from aiep_agents.common.llm.port import ChatRequest, Message, ToolCall
from aiep_agents.common.prompts import PromptTemplate, untrusted
from aiep_agents.common.tools import ToolClient, ToolOutcome

log = structlog.get_logger(__name__)

WORK_TOOLS = (
    dev.TOOL_LIST_DIR,
    dev.TOOL_READ_FILE,
    dev.TOOL_SEARCH,
    dev.TOOL_WRITE_FILE,
    dev.TOOL_DELETE_FILE,
    dev.TOOL_RUN_COMMAND,
    dev.TOOL_GIT_STATUS,
    dev.TOOL_GIT_DIFF,
)
TEST_PROGRAMS = {"pytest", "jest", "vitest", "npm", "npx", "yarn", "pnpm", "make", "tox", "nox"}
MAX_CONTEXT_CHARS = 400_000
OLD_TOOL_RESULT_CHARS = 600


@dataclass
class LoopResult:
    summary: str
    steps: int
    stopped_reason: str
    files_changed: list[str] = field(default_factory=list)
    commands: list[CommandEvidence] = field(default_factory=list)

    def tests_passed(self) -> bool | None:
        runs = [c for c in self.commands if _is_test_command(c.command)]
        return runs[-1].exit_code == 0 if runs else None


def _is_test_command(argv: list[str]) -> bool:
    if not argv:
        return False
    if argv[0] in ("python", "python3") and len(argv) > 2 and argv[1] == "-m":
        return argv[2] in ("pytest", "unittest", "tox", "nox")
    if argv[0] in ("npm", "yarn", "pnpm"):
        return "test" in argv[1:3]
    return argv[0] in TEST_PROGRAMS - {"npm", "yarn", "pnpm"}


def _compact(messages: list[Message]) -> list[Message]:
    """Keep the conversation under budget: shorten old tool results first (newest stay intact)."""
    total = sum(len(m.content) for m in messages)
    if total <= MAX_CONTEXT_CHARS:
        return messages
    out = list(messages)
    for i, m in enumerate(out[:-8]):
        if m.role == "tool" and len(m.content) > OLD_TOOL_RESULT_CHARS:
            out[i] = Message(
                "tool", m.content[:OLD_TOOL_RESULT_CHARS] + "…(older result shortened)", (), m.tool_call_id
            )
            total = sum(len(x.content) for x in out)
            if total <= MAX_CONTEXT_CHARS:
                break
    return out


async def tool_loop(
    ctx: SkillContext,
    tools: ToolClient,
    messages: list[Message],
    *,
    allowed: tuple[str, ...],
    max_steps: int,
    max_tokens: int,
) -> LoopResult:
    specs = [s for s in await tools.specs() if s.name in allowed]
    if not specs:
        raise SkillError("ToolsUnavailable", "the MCP gateway offers none of the tools this skill needs")
    result = LoopResult(summary="", steps=0, stopped_reason="step_limit")
    files: dict[str, None] = {}
    convo = list(messages)
    for step in range(1, max_steps + 1):
        result.steps = step
        answer = await ctx.llm.chat(
            ChatRequest(
                messages=_compact(convo),
                model=ctx.model,
                fallback_models=ctx.fallback_models,
                temperature=0.1,
                max_tokens=max_tokens,
                tools=tuple(specs),
            )
        )
        if not answer.tool_calls:
            result.summary = answer.content.strip()
            result.stopped_reason = "done"
            break
        convo.append(Message("assistant", answer.content or "", tuple(answer.tool_calls)))
        for call in answer.tool_calls:
            outcome = await _invoke(tools, call, allowed)
            _observe(call, outcome, files, result.commands)
            convo.append(Message("tool", outcome.for_model(), tool_call_id=call.id))
    if result.stopped_reason == "step_limit":
        result.summary = f"Stopped after {max_steps} steps without a final answer."
    result.files_changed = list(files)
    log.info(
        "tool_loop_finished",
        steps=result.steps,
        reason=result.stopped_reason,
        files=len(result.files_changed),
        commands=len(result.commands),
    )
    return result


async def _invoke(tools: ToolClient, call: ToolCall, allowed: tuple[str, ...]) -> ToolOutcome:
    if call.name not in allowed:
        return ToolOutcome(False, {}, f"tool '{call.name}' is not available for this task")
    try:
        args = json.loads(call.arguments or "{}")
    except json.JSONDecodeError:
        return ToolOutcome(False, {}, "arguments were not valid JSON")
    if not isinstance(args, dict):
        return ToolOutcome(False, {}, "arguments must be a JSON object")
    return await tools.call(call.name, args)


def _observe(
    call: ToolCall, outcome: ToolOutcome, files: dict[str, None], commands: list[CommandEvidence]
) -> None:
    if not outcome.ok:
        return
    if call.name in (dev.TOOL_WRITE_FILE, dev.TOOL_DELETE_FILE) and outcome.data.get("path"):
        files[str(outcome.data["path"])] = None
    if call.name == dev.TOOL_RUN_COMMAND:
        try:
            argv = [str(a) for a in json.loads(call.arguments).get("argv", [])]
        except (json.JSONDecodeError, AttributeError):
            argv = []
        tail = (str(outcome.data.get("stdout", "")) + str(outcome.data.get("stderr", "")))[-2000:]
        commands.append(
            CommandEvidence(command=argv, exit_code=int(outcome.data.get("exit_code", -1)), output_tail=tail)
        )


# --------------------------------------------------------------------------- rendering


def _task_block(t: TaskBrief) -> str:
    lines = [f"{t.ref} {t.title}".strip(), "", t.description or "(no description)"]
    if t.acceptance_criteria:
        lines += ["", "Acceptance criteria:", *(f"- {c}" for c in t.acceptance_criteria)]
    return untrusted("task", "\n".join(lines))


def _design_block(i: DevInput) -> str:
    parts = []
    for tag, value in (
        ("architecture", i.architecture),
        ("schema_design", i.schema_design),
        ("api_design", i.api_design),
    ):
        if value:
            parts.append(untrusted(tag, json.dumps(value, ensure_ascii=False, indent=1)[:30_000]))
    return "\n\n".join(parts) if parts else "No design documents were provided."


def _feedback_block(i: DevInput) -> str:
    return untrusted("feedback", i.feedback) if i.feedback else "This is the first attempt."


def render_implement(t: PromptTemplate, i: DevInput) -> list[Message]:
    return t.render(
        branch=i.tools.branch, task=_task_block(i.task), design=_design_block(i), feedback=_feedback_block(i)
    )


def render_fix(t: PromptTemplate, i: DevInput) -> list[Message]:
    feedback = untrusted(
        "feedback", i.feedback or "(no details were given; run the tests to find the failure)"
    )
    return t.render(
        branch=i.tools.branch, feedback=feedback, task=_task_block(i.task), design=_design_block(i)
    )


def render_tests(t: PromptTemplate, i: DevInput) -> list[Message]:
    summary = untrusted("implementation_summary", i.implementation_summary or "(no summary)")
    return t.render(
        branch=i.tools.branch,
        task=_task_block(i.task),
        implementation_summary=summary,
        feedback=_feedback_block(i),
    )


def dev_output(r: LoopResult) -> DevOutput:
    return DevOutput(
        summary=r.summary[:10_000] or "(no summary)",
        files_changed=r.files_changed[:500],
        commands=r.commands[-100:],
        tests_passed=r.tests_passed(),
        steps=r.steps,
        stopped_reason=r.stopped_reason,
    )


# --------------------------------------------------------------------------- pr.submit


async def submit_pr(tools: ToolClient, i: PrInput) -> PrOutput:
    """Commit everything, push the task branch, open (or find) the PR. Every step is idempotent."""

    async def must(name: str, args: dict[str, Any]) -> dict[str, Any]:
        out = await tools.call(name, args)
        if not out.ok:
            raise SkillError("ToolFailed", f"{name}: {out.error}")
        return out.data

    t = i.task
    title = f"{t.ref}: {t.title}".strip(": ") if t.ref else t.title
    message = f"{title}\n\n{i.summary.strip()[:3000]}\n\nAIEP-Task: {t.task_id}".strip()
    commit = await must(dev.TOOL_GIT_COMMIT, {"message": message})
    pushed = await must(dev.TOOL_PUSH, {})
    if commit.get("ahead") == 0:
        # Nothing beyond the base branch (an earlier task already did this work): GitHub refuses a PR with no
        # commits, so report it instead. The branch is still pushed, so the platform can check this with
        # GitHub rather than take the agent's word for it. None (unknown) goes on to open the PR as before.
        return PrOutput(
            number=0,
            url="",
            head_sha=str(pushed["sha"]),
            branch=i.tools.branch,
            base_branch=i.tools.base_branch,
            commit_sha=str(pushed["sha"]),
            files_changed=[],
            created=False,
            no_changes=True,
        )
    tests = {True: "passing in the sandbox", False: "FAILING in the sandbox", None: "not run"}[i.tests_passed]
    body = "\n".join(
        [
            f"Implements **{title}** (AIEP task `{t.task_id}`).",
            "",
            "## Summary",
            i.summary.strip()[:20_000] or "(no summary)",
            "",
            f"## Tests\nTests are {tests}; CI results are attached to this PR.",
            "",
            "_Opened by the AIEP Engineering Agent. Agents cannot merge: a person reviews and merges._",
        ]
    )
    pr = await must(dev.TOOL_OPEN_PR, {"title": title[:250], "body": body})
    return PrOutput(
        number=int(pr["number"]),
        url=str(pr["url"]),
        head_sha=str(pr.get("head_sha") or pushed["sha"]),
        branch=i.tools.branch,
        base_branch=i.tools.base_branch,
        commit_sha=str(pushed["sha"]),
        files_changed=[str(f) for f in commit.get("files", [])],
        created=bool(pr.get("created")),
    )
