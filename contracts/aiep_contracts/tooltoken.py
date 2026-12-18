"""Per-execution MCP tool tokens: HMAC-SHA256 signed claims, minted by the worker, verified by the MCP gateway.

Format: `aiep1.<base64url(json claims)>.<base64url(hmac)>`. The shared secret (`MCP_TOKEN_SECRET`) lives only in
the worker and the gateway. A token is bound to one workspace, repo, branch and agent execution, and expires.
Standard library only, so both sides share exactly this code.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from pydantic import BaseModel, Field, ValidationError

PREFIX = "aiep1"


class ToolTokenClaims(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=64)
    project_id: str
    execution_id: str
    agent: str
    repo: str
    branch: str
    base_branch: str
    branch_prefix: str = Field(description="Every branch this token may push starts with this")
    exp: int = Field(description="Unix seconds")


class InvalidToolToken(Exception):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), f"{PREFIX}.{body}".encode(), hashlib.sha256).digest())


def mint(secret: str, claims: ToolTokenClaims) -> str:
    if len(secret) < 32:
        raise ValueError("MCP_TOKEN_SECRET must be at least 32 characters")
    body = _b64(json.dumps(claims.model_dump(), separators=(",", ":"), sort_keys=True).encode())
    return f"{PREFIX}.{body}.{_sign(secret, body)}"


def verify(secret: str, token: str | None, *, now: float | None = None) -> ToolTokenClaims:
    if not secret or not token:
        raise InvalidToolToken("missing token")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise InvalidToolToken("malformed token")
    _, body, sig = parts
    if not hmac.compare_digest(_sign(secret, body), sig):
        raise InvalidToolToken("bad signature")
    try:
        raw: dict[str, Any] = json.loads(_unb64(body))
        claims = ToolTokenClaims.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        raise InvalidToolToken("bad claims") from exc
    if claims.exp < (now if now is not None else time.time()):
        raise InvalidToolToken("token expired")
    return claims
