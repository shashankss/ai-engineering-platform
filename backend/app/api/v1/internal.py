"""A2A push-notification callbacks from agents.

Authenticated per task: the agent echoes the random token we gave it (header `X-A2A-Notification-Token`), and
only its SHA-256 is stored. The body is untrusted: it must parse as an A2A Task and match the task we started.
Recording is DB-only and quick (no LLM or agent calls here), so it runs in the request.
"""

from __future__ import annotations

import hmac
import uuid
from typing import Annotated, Any

from aiep_contracts.a2a import NOTIFICATION_TOKEN_HEADER, Task
from fastapi import APIRouter, Body, Header, Request, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.api.deps import SessionDep, SettingsDep
from app.core.errors import AppError, NotFound, Unauthorized
from app.persistence.db import Database
from app.persistence.models import A2ATask
from app.services import delegation, tool_audit

router = APIRouter(tags=["internal"], include_in_schema=False)


@router.post("/internal/a2a/callbacks/{a2a_task_id}", status_code=status.HTTP_202_ACCEPTED)
async def a2a_callback(
    a2a_task_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    body: Annotated[dict[str, Any], Body()],
    token: Annotated[str | None, Header(alias=NOTIFICATION_TOKEN_HEADER)] = None,
) -> JSONResponse:
    row = await session.get(A2ATask, a2a_task_id)
    if row is None:
        raise NotFound("Unknown task")
    if not delegation.verify_token(row, token):
        raise Unauthorized("Invalid notification token")
    try:
        task = Task.model_validate(body)
    except ValidationError as exc:
        raise AppError("Body is not an A2A Task") from exc
    if not row.remote_task_id.startswith("pending:") and task.id != row.remote_task_id:
        raise AppError("Task id does not match the delegated task")
    await session.close()  # complete() uses its own transaction
    db: Database = request.app.state.db
    changed = await delegation.complete(db.sessionmaker, a2a_task_id, task)
    return JSONResponse({"recorded": changed}, status_code=202 if changed else 200)


def _audit_token_ok(settings: SettingsDep, authorization: str | None) -> None:
    expected = settings.tool_audit_token.get_secret_value()
    given = (authorization or "").removeprefix("Bearer ").strip()
    if len(expected) < 24 or not hmac.compare_digest(given, expected):
        raise Unauthorized("Invalid tool audit token")


@router.post("/internal/tool-invocations", status_code=status.HTTP_201_CREATED)
async def tool_invocation_started(
    body: tool_audit.ToolCallStarted,
    session: SessionDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    """Called by the MCP gateway before every tool call (allowed or denied)."""
    _audit_token_ok(settings, authorization)
    inv = await tool_audit.start(session, body)
    await session.commit()
    return {"id": str(inv.id)}


@router.patch("/internal/tool-invocations/{invocation_id}")
async def tool_invocation_finished(
    invocation_id: uuid.UUID,
    body: tool_audit.ToolCallFinished,
    session: SessionDep,
    settings: SettingsDep,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, str]:
    _audit_token_ok(settings, authorization)
    inv = await tool_audit.finish(session, invocation_id, body)
    await session.commit()
    return {"id": str(inv.id)}
