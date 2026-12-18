from __future__ import annotations

import time

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.errors import Unauthorized
from app.core.logging import REDACTED, SecretRedactor
from app.core.security import create_access_token, decode_access_token, hash_password, verify_password
from app.domain.enums import UserRole
from app.persistence.base import uuid7


def _settings(**kw: object) -> Settings:
    base: dict[str, object] = {"jwt_secret": SecretStr("x" * 40), "_env_file": None}
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


class TestSettings:
    def test_service_tokens_parsed(self) -> None:
        s = _settings(service_tokens=SecretStr("sup:tok-a, eng:tok-b,broken,:x"))
        assert s.parsed_service_tokens() == {"tok-a": "sup", "tok-b": "eng"}

    @pytest.mark.parametrize("secret", ["change-me", "short", "change-me-generate-64-random-bytes-xxxxxxxx"])
    def test_production_rejects_weak_jwt_secret(self, secret: str) -> None:
        with pytest.raises(ValueError, match="JWT_SECRET"):
            _settings(environment="production", jwt_secret=SecretStr(secret)).validate_for_runtime()

    def test_development_allows_placeholder(self) -> None:
        _settings(environment="development", jwt_secret=SecretStr("change-me")).validate_for_runtime()

    def test_secret_values_excludes_placeholders(self) -> None:
        s = _settings(jwt_secret=SecretStr("change-me"), service_tokens=SecretStr("a:real-token-123"))
        assert s.secret_values() == ["real-token-123"]


class TestRedaction:
    def test_sensitive_keys_masked(self) -> None:
        r = SecretRedactor()
        out = r(None, "info", {"event": "x", "api_key": "abc", "nested": {"password": "p", "ok": 1}})
        assert out["api_key"] == REDACTED
        assert out["nested"] == {"password": REDACTED, "ok": 1}

    def test_known_secret_values_scrubbed_inside_text(self) -> None:
        r = SecretRedactor(["super-secret-value"])
        out = r(None, "info", {"event": "failed with super-secret-value in url"})
        assert "super-secret-value" not in out["event"]

    @pytest.mark.parametrize(
        "text",
        [
            "Authorization: Bearer abc.def.ghi",
            "key sk-or-v1-0123456789abcdefABCDEF",
            "token ghp_0123456789abcdefghijABCDEFGHIJ",
            "jwt eyJhbGciOi.eyJzdWIiOiIx.sig_nature",
        ],
    )
    def test_token_patterns_scrubbed(self, text: str) -> None:
        out = SecretRedactor().scrub_text(text)
        assert REDACTED in out

    def test_lists_are_scrubbed(self) -> None:
        assert SecretRedactor(["s3cr3t!"]).scrub(["a s3cr3t!"]) == [f"a {REDACTED}"]


class TestSecurity:
    def test_password_roundtrip(self) -> None:
        h = hash_password("pw-123456")
        assert h.startswith("$argon2id$")
        assert verify_password("pw-123456", h)
        assert not verify_password("wrong", h)
        assert not verify_password("pw", "not-a-hash")

    def test_jwt_roundtrip(self) -> None:
        s = _settings()
        token, ttl = create_access_token(s, subject="u1", role=UserRole.ADMIN.value)
        claims = decode_access_token(s, token)
        assert claims["sub"] == "u1"
        assert claims["role"] == "admin"
        assert ttl == 3600

    def test_jwt_wrong_secret_rejected(self) -> None:
        token, _ = create_access_token(_settings(), subject="u1", role="admin")
        with pytest.raises(Unauthorized):
            decode_access_token(_settings(jwt_secret=SecretStr("y" * 40)), token)

    def test_jwt_expired_rejected(self) -> None:
        s = _settings(access_token_ttl_minutes=-1)
        token, _ = create_access_token(s, subject="u1", role="admin")
        with pytest.raises(Unauthorized):
            decode_access_token(s, token)


def test_uuid7_is_versioned_and_time_ordered() -> None:
    a = uuid7()
    time.sleep(0.002)
    b = uuid7()
    assert a.version == 7
    assert a.variant == "specified in RFC 4122"
    assert a < b
