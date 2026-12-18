"""Sandbox runner HTTP API (internal tools network only; bearer token from the MCP gateway).

PUT    /v1/workspaces/{id}        ensure the container (idempotent)
POST   /v1/workspaces/{id}/exec   run argv inside it (no shell), with a timeout and output limits
DELETE /v1/workspaces/{id}        remove it
GET    /health
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

import structlog
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from aiep_sandbox.config import SandboxSettings
from aiep_sandbox.docker import DockerClient, DockerError
from aiep_sandbox.runner import WORKDIR, InvalidWorkspace, SandboxRunner

log = structlog.get_logger(__name__)


class ExecRequest(BaseModel):
    argv: list[str] = Field(min_length=1, max_length=200)
    cwd: str = WORKDIR
    timeout_seconds: int = Field(default=300, ge=1, le=3600)


class ExecResponse(BaseModel):
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    duration_ms: int
    timed_out: bool


def create_app(
    settings: SandboxSettings, docker: DockerClient | None = None, *, reaper: bool = True
) -> FastAPI:
    client = docker or DockerClient(settings.docker_socket)
    runner = SandboxRunner(client, settings)
    token = settings.sandbox_runner_token.get_secret_value()

    async def reap_forever() -> None:
        while True:
            await asyncio.sleep(settings.reap_interval_seconds)
            try:
                n = await runner.reap()
                if n:
                    log.info("sandbox_reaped", removed=n)
            except Exception as exc:  # keep reaping
                log.warning("sandbox_reap_failed", error=type(exc).__name__)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(reap_forever()) if reaper else None
        yield
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await client.aclose()

    app = FastAPI(title="aiep sandbox runner", lifespan=lifespan, docs_url=None, redoc_url=None)

    def auth(authorization: Annotated[str | None, Header()] = None) -> None:
        given = (authorization or "").removeprefix("Bearer ").strip()
        if not token or not hmac.compare_digest(given, token):
            raise HTTPException(401, "invalid token")

    def guard(exc: Exception) -> HTTPException:
        if isinstance(exc, InvalidWorkspace | ValueError):
            return HTTPException(422, str(exc))
        if isinstance(exc, DockerError):
            log.warning("docker_error", status=exc.status)
            return HTTPException(502, "sandbox engine error")
        raise exc

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.put("/v1/workspaces/{workspace_id}", dependencies=[Depends(auth)])
    async def ensure(workspace_id: str) -> dict[str, str]:
        try:
            return {"container": await runner.ensure(workspace_id)}
        except Exception as exc:
            raise guard(exc) from exc

    @app.post("/v1/workspaces/{workspace_id}/exec", dependencies=[Depends(auth)])
    async def run(workspace_id: str, body: ExecRequest) -> ExecResponse:
        try:
            r = await runner.run(workspace_id, body.argv, cwd=body.cwd, timeout=body.timeout_seconds)
        except Exception as exc:
            raise guard(exc) from exc
        return ExecResponse(**r.__dict__)

    @app.delete("/v1/workspaces/{workspace_id}", dependencies=[Depends(auth)])
    async def destroy(workspace_id: str) -> dict[str, bool]:
        try:
            return {"removed": await runner.destroy(workspace_id)}
        except Exception as exc:
            raise guard(exc) from exc

    return app
