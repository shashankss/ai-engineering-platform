from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse

from app.api.deps import SessionDep, SettingsDep
from app.services.webhooks import store_openproject_webhook, verify_signature

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
MAX_BODY = 2 * 1024 * 1024


@router.post("/openproject", status_code=202)
async def openproject_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    signature: Annotated[str | None, Header(alias="X-OP-Signature")] = None,
) -> JSONResponse:
    secret = settings.openproject_webhook_secret.get_secret_value()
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
    valid = verify_signature(secret, body, signature)
    ev, duplicate = await store_openproject_webhook(session, body, valid)
    if not valid:
        return JSONResponse(
            {"title": "Invalid signature", "status": 401},
            status_code=401,
            media_type="application/problem+json",
        )
    if duplicate:
        return JSONResponse({"status": "duplicate"}, status_code=200)
    return JSONResponse({"status": "accepted", "id": str(ev.id) if ev else None}, status_code=202)
