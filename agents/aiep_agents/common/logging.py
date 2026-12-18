"""JSON logging with secret scrubbing. Log IDs, counts and costs; never prompt or completion bodies."""

from __future__ import annotations

import logging
import re
from collections.abc import MutableMapping
from typing import Any

import structlog

_PATTERNS = [
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
]


def _scrubber(secrets: list[str]) -> Any:
    def scrub(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        for key, value in list(event.items()):
            if isinstance(value, str):
                for s in secrets:
                    if s in value:
                        value = value.replace(s, "[REDACTED]")
                for p in _PATTERNS:
                    value = p.sub("[REDACTED]", value)
                event[key] = value
        return event

    return scrub


def configure_logging(level: str, secrets: list[str]) -> None:
    logging.basicConfig(level=level.upper(), format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _scrubber(secrets),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
    )
