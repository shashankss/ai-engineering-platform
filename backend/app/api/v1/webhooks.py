from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from app.api.deps import SessionDep, SettingsDep
from app.services.webhooks import store_github_webhook, store_jira_webhook, verify_signature

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
MAX_BODY = 2 * 1024 * 1024


@router.post("/jira", status_code=202)
async def jira_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    signature: Annotated[str | None, Header(alias="X-Hub-Signature")] = None,
    delivery: Annotated[str | None, Header(alias="X-Atlassian-Webhook-Identifier")] = None,
) -> JSONResponse:
    """Jira Cloud admin webhook with a secret: HMAC-SHA256 in `X-Hub-Signature: sha256=<hex>`."""
    secret = settings.jira_webhook_secret.get_secret_value()
    if not secret:
        return JSONResponse(
            {"title": "Webhook secret not configured", "status": 503},
            status_code=503,
            media_type="application/problem+json",
        )
    body = await request.body()
    if len(body) > MAX_BODY:
        return JSONResponse(
            {"title": "Payload Too Large", "status": 413},
            status_code=413,
            media_type="application/problem+json",
        )
    valid = bool(signature and signature.startswith("sha256=")) and verify_signature(secret, body, signature)
    ev, duplicate = await store_jira_webhook(session, body, valid, delivery)
    if not valid:
        return JSONResponse(
            {"title": "Invalid signature", "status": 401},
            status_code=401,
            media_type="application/problem+json",
        )
    if duplicate:
        return JSONResponse({"status": "duplicate"}, status_code=200)
    return JSONResponse({"status": "accepted", "id": str(ev.id) if ev else None}, status_code=202)


@router.post("/github", status_code=202)
async def github_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    signature: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
    event: Annotated[str | None, Header(alias="X-GitHub-Event")] = None,
    delivery: Annotated[str | None, Header(alias="X-GitHub-Delivery")] = None,
) -> JSONResponse:
    """Verify (HMAC-SHA256) -> persist (deduplicated by delivery id) -> 202. The worker processes it."""
    secret = settings.github_webhook_secret.get_secret_value()
    if not secret or secret.startswith("change-me"):
        return JSONResponse(
            {"title": "Webhook secret not configured", "status": 503},
            status_code=503,
            media_type="application/problem+json",
        )
    body = await request.body()
    if len(body) > MAX_BODY * 12:  # GitHub caps payloads at 25 MB; we accept up to 24 MB
        return JSONResponse(
            {"title": "Payload Too Large", "status": 413},
            status_code=413,
            media_type="application/problem+json",
        )
    valid = bool(signature and signature.startswith("sha256=")) and verify_signature(secret, body, signature)
    ev, duplicate = await store_github_webhook(session, body, valid, delivery, event)
    if not valid:
        return JSONResponse(
            {"title": "Invalid signature", "status": 401},
            status_code=401,
            media_type="application/problem+json",
        )
    if duplicate:
        return JSONResponse({"status": "duplicate"}, status_code=200)
    return JSONResponse({"status": "accepted", "id": str(ev.id) if ev else None}, status_code=202)
