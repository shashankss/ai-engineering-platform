from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.api.deps import SessionDep, SettingsDep, ViewerDep
from app.core.errors import NotFound
from app.domain.schemas import LoginRequest, TokenResponse, UserOut
from app.persistence.models import User
from app.services import users

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, session: SessionDep, settings: SettingsDep) -> TokenResponse:
    token, ttl = await users.authenticate(session, settings, body.email, body.password)
    return TokenResponse(access_token=token, expires_in=ttl)


@router.get("/me", response_model=UserOut)
async def me(principal: ViewerDep, session: SessionDep) -> User:
    user = await session.get(User, uuid.UUID(principal.actor_id))
    if not user or not user.is_active:
        raise NotFound("User not found")
    return user
