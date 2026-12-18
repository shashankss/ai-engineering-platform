"""A2A server wrapper: exposes a BaseAgent over A2A JSON-RPC (v0.3 subset).

- `GET /.well-known/agent-card.json` (public, as the spec requires for discovery)
- `POST /a2a` (bearer token): `message/send` (blocking or not), `tasks/get`, `tasks/cancel`
- `GET /health`

The request is one DataPart holding a `SkillRequest`. A repeated `messageId` returns the existing task instead
of running the skill again, so an orchestrator retry after a lost response does not double-spend.
Tasks live in memory (bounded). If the agent restarts, `tasks/get` returns TaskNotFound and the orchestrator
re-submits; durable agent-side task storage arrives with async delegation in Phase 4.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import structlog
from aiep_contracts.a2a import (
    CARD_PATH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    NOTIFICATION_TOKEN_HEADER,
    PARSE_ERROR,
    TASK_NOT_CANCELABLE,
    TASK_NOT_FOUND,
    Artifact,
    DataPart,
    JSONRPCError,
    JSONRPCRequest,
    JSONRPCResponse,
    Message,
    MessageSendParams,
    PushNotificationConfig,
    Task,
    TaskIdParams,
    TaskState,
    TaskStatus,
    TextPart,
)
from aiep_contracts.skills import (
    SKILL_FAILURE_KEY,
    SKILL_REQUEST_KEY,
    SKILL_RESULT_KEY,
    SkillFailure,
    SkillRequest,
)
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from aiep_agents.common.base import BaseAgent, SkillError

log = structlog.get_logger(__name__)


class RPCError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.error = JSONRPCError(code=code, message=message, data=data)


class TaskStore:
    def __init__(self, capacity: int = 1000) -> None:
        self._tasks: OrderedDict[str, Task] = OrderedDict()
        self._by_message: dict[str, str] = {}
        self._running: dict[str, asyncio.Task[None]] = {}
        self._capacity = capacity

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def by_message(self, message_id: str) -> Task | None:
        tid = self._by_message.get(message_id)
        return self._tasks.get(tid) if tid else None

    def put(self, task: Task, message_id: str | None = None) -> None:
        self._tasks[task.id] = task
        self._tasks.move_to_end(task.id)
        if message_id:
            self._by_message[message_id] = task.id
        while len(self._tasks) > self._capacity:
            old_id, _ = self._tasks.popitem(last=False)
            self._by_message = {m: t for m, t in self._by_message.items() if t != old_id}

    def set_state(self, task_id: str, state: TaskState, message: Message | None = None) -> Task:
        task = self._tasks[task_id]
        task.status = TaskStatus(state=state, message=message)
        return task


def _agent_message(task: Task, parts: list[Any]) -> Message:
    return Message(
        message_id=str(uuid.uuid4()), role="agent", parts=parts, task_id=task.id, context_id=task.context_id
    )


def create_a2a_app(
    agent: BaseAgent,
    *,
    public_url: str,
    token: str,
    max_concurrency: int = 4,
    notify_transport: httpx.AsyncBaseTransport | None = None,
    notify_backoff: float = 1.0,
    cleanup: Callable[[], Awaitable[None]] | None = None,
) -> FastAPI:
    if not token:
        raise ValueError("AGENT_A2A_TOKEN is not set; refusing to serve A2A without authentication")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await notifier.aclose()
        if cleanup is not None:
            await cleanup()

    app = FastAPI(
        title=f"{agent.name} (A2A)", version=agent.version, docs_url=None, redoc_url=None, lifespan=lifespan
    )
    store = TaskStore()
    slots = asyncio.Semaphore(max_concurrency)
    card = agent.card(public_url)
    app.state.store = store
    notifier = httpx.AsyncClient(timeout=15.0, transport=notify_transport)

    async def notify(task: Task, cfg: PushNotificationConfig) -> None:
        """POST the terminal task to the orchestrator. Best effort with retries: the orchestrator also polls
        `tasks/get` (reconciler), so a lost notification only delays completion."""
        headers = {NOTIFICATION_TOKEN_HEADER: cfg.token} if cfg.token else {}
        for attempt in range(1, 4):
            try:
                resp = await notifier.post(cfg.url, json=task.wire(), headers=headers)
                if resp.status_code < 500:
                    if not resp.is_success:
                        log.warning("push_rejected", status=resp.status_code, task_id=task.id)
                    return
            except httpx.HTTPError as exc:
                log.warning("push_failed", attempt=attempt, error=type(exc).__name__, task_id=task.id)
            await asyncio.sleep(notify_backoff * 2 ** (attempt - 1))

    @app.get(CARD_PATH)
    async def agent_card() -> dict[str, Any]:
        return card.wire()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "agent": agent.name, "running": len(store._running)}

    async def run(task_id: str, req: SkillRequest, push: PushNotificationConfig | None) -> None:
        try:
            await execute(task_id, req)
        finally:
            if push is not None and store._tasks[task_id].status.state.terminal:
                await notify(store._tasks[task_id], push)

    async def execute(task_id: str, req: SkillRequest) -> None:
        async with slots:
            store.set_state(task_id, TaskState.WORKING)
            task = store._tasks[task_id]
            try:
                result = await agent.execute(req)
            except SkillError as exc:
                failure = exc.failure.model_copy(update={"skill": req.skill})
                store.set_state(task_id, TaskState.FAILED, _failure_message(task, failure))
            except asyncio.CancelledError:
                store.set_state(task_id, TaskState.CANCELED)
                raise
            except Exception as exc:  # unexpected: report, don't leak internals
                log.exception("skill_crashed", skill=req.skill)
                failure = SkillFailure(skill=req.skill, error_class=type(exc).__name__, message="agent error")
                store.set_state(task_id, TaskState.FAILED, _failure_message(task, failure))
            else:
                task.artifacts = [
                    Artifact(
                        artifact_id=str(uuid.uuid4()),
                        name=f"{req.skill} result",
                        parts=[DataPart(data={SKILL_RESULT_KEY: result.model_dump(mode="json")})],
                    )
                ]
                store.set_state(task_id, TaskState.COMPLETED)

    async def message_send(params: dict[str, Any]) -> Task:
        try:
            p = MessageSendParams.model_validate(params)
        except ValidationError as exc:
            raise RPCError(INVALID_PARAMS, "invalid message/send params", exc.errors()[:5]) from exc
        existing = store.by_message(p.message.message_id)
        if existing is not None:
            return existing
        data = p.message.data() or {}
        try:
            req = SkillRequest.model_validate(data.get(SKILL_REQUEST_KEY))
        except ValidationError as exc:
            raise RPCError(INVALID_PARAMS, f"message needs a DataPart with '{SKILL_REQUEST_KEY}'") from exc
        task = Task(
            id=str(uuid.uuid4()),
            context_id=p.message.context_id or str(uuid.uuid4()),
            status=TaskStatus(state=TaskState.SUBMITTED),
            metadata={"skill": req.skill},
        )
        store.put(task, p.message.message_id)
        if req.skill not in agent.skills:
            failure = SkillFailure(skill=req.skill, error_class="UnknownSkill", message="skill not offered")
            store.set_state(task.id, TaskState.REJECTED, _failure_message(task, failure))
            return task
        blocking = (
            p.configuration.blocking if p.configuration and p.configuration.blocking is not None else True
        )
        push = p.configuration.push_notification_config if p.configuration else None
        job = asyncio.create_task(run(task.id, req, push))
        store._running[task.id] = job
        job.add_done_callback(lambda _: store._running.pop(task.id, None))
        if blocking:
            await asyncio.shield(job)
        return store._tasks[task.id]

    async def tasks_get(params: dict[str, Any]) -> Task:
        try:
            p = TaskIdParams.model_validate(params)
        except ValidationError as exc:
            raise RPCError(INVALID_PARAMS, "invalid tasks/get params") from exc
        task = store.get(p.id)
        if task is None:
            raise RPCError(TASK_NOT_FOUND, "Task not found")
        return task

    async def tasks_cancel(params: dict[str, Any]) -> Task:
        task = await tasks_get(params)
        job = store._running.get(task.id)
        if task.status.state.terminal or job is None:
            raise RPCError(TASK_NOT_CANCELABLE, "Task cannot be canceled")
        job.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await job
        return store._tasks[task.id]

    methods = {"message/send": message_send, "tasks/get": tasks_get, "tasks/cancel": tasks_cancel}

    @app.post("/a2a")
    async def a2a(request: Request) -> JSONResponse:
        auth = request.headers.get("authorization", "")
        presented = auth[7:] if auth.lower().startswith("bearer ") else ""
        if not presented or not hmac.compare_digest(presented.encode(), token.encode()):
            return JSONResponse(
                {"detail": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
        try:
            body = await request.json()
        except ValueError:
            return _rpc(None, error=JSONRPCError(code=PARSE_ERROR, message="Parse error"))
        try:
            rpc = JSONRPCRequest.model_validate(body)
        except ValidationError:
            return _rpc(None, error=JSONRPCError(code=INVALID_REQUEST, message="Invalid Request"))
        handler = methods.get(rpc.method)
        if handler is None:
            return _rpc(rpc.id, error=JSONRPCError(code=METHOD_NOT_FOUND, message="Method not found"))
        try:
            result = await handler(rpc.params or {})
        except RPCError as exc:
            return _rpc(rpc.id, error=exc.error)
        except Exception:
            log.exception("a2a_internal_error", method=rpc.method)
            return _rpc(rpc.id, error=JSONRPCError(code=INTERNAL_ERROR, message="Internal error"))
        return _rpc(rpc.id, result=result.wire())

    return app


def _failure_message(task: Task, failure: SkillFailure) -> Message:
    return _agent_message(
        task,
        [TextPart(text=failure.message), DataPart(data={SKILL_FAILURE_KEY: failure.model_dump(mode="json")})],
    )


def _rpc(rid: str | int | None, *, result: Any = None, error: JSONRPCError | None = None) -> JSONResponse:
    resp = JSONRPCResponse(id=rid, result=result, error=error)
    return JSONResponse(
        resp.model_dump(mode="json", exclude_none=True) | ({"result": result} if error is None else {})
    )
