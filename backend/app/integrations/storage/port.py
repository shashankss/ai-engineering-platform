"""ArtifactStore port: large artifacts (SRS, plans, architecture docs, logs) live outside the database."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class StoredObject:
    uri: str
    sha256: str
    size_bytes: int


class ArtifactNotFound(Exception):
    pass


class ArtifactStore(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> StoredObject:
        """Write immutably. Writing identical bytes to an existing key is a no-op (idempotent replays)."""
        ...

    async def get(self, uri: str) -> bytes: ...
