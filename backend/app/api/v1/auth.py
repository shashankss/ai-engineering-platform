from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from app.api.deps import SessionDep, SettingsDep, ViewerDep
from app.core.errors import NotFound, Unauthorized
from app.core.throttle import LoginThrottle
from app.domain.schemas import LoginRequest, TokenResponse, UserOut
from app.persistence.models import User
from app.services import users

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, session: SessionDep, settings: SettingsDep, request: Request
) -> TokenResponse:
    throttle = LoginThrottle(
        request.app.state.redis,
        max_failures=settings.login_max_failures,
        window_seconds=settings.login_lockout_seconds,
    )
    ip = request.client.host if request.client else ""
    await throttle.check(body.email, ip)
    try:
        token, ttl = await users.authenticate(session, settings, body.email, body.password)
    except Unauthorized:
        await throttle.failed(body.email, ip)
        raise
    await throttle.succeeded(body.email)
    return TokenResponse(access_token=token, expires_in=ttl)


@router.get("/me", response_model=UserOut)
async def me(principal: ViewerDep, session: SessionDep) -> User:
    user = await session.get(User, uuid.UUID(principal.actor_id))
    if not user or not user.is_active:
        raise NotFound("User not found")
    return user
