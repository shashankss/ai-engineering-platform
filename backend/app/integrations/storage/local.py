"""Filesystem artifact store on a volume shared by api and worker (`local:` URIs).

Used until the S3-compatible store is chosen (minio/minio is no longer published). Keys are validated so a
URI can never point outside the root.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from pathlib import Path

from app.integrations.storage.port import ArtifactNotFound, StoredObject

SCHEME = "local:"
_SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*$")


class LocalArtifactStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        if not _SAFE_KEY.match(key) or ".." in key.split("/"):
            raise ValueError(f"invalid artifact key {key!r}")
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"invalid artifact key {key!r}")
        return path

    async def put(self, key: str, data: bytes, content_type: str) -> StoredObject:
        path = self._path(key)
        digest = hashlib.sha256(data).hexdigest()
        await asyncio.to_thread(self._write, path, data, digest)
        return StoredObject(uri=SCHEME + key, sha256=digest, size_bytes=len(data))

    @staticmethod
    def _write(path: Path, data: bytes, digest: str) -> None:
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() == digest:
                return
            raise FileExistsError(f"artifact {path.name} already exists with different content")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    async def get(self, uri: str) -> bytes:
        if not uri.startswith(SCHEME):
            raise ArtifactNotFound(f"not a local artifact URI: {uri}")
        path = self._path(uri[len(SCHEME) :])
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError as exc:
            raise ArtifactNotFound(uri) from exc


class MemoryArtifactStore:
    """In-process store for tests and single-process dev."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, content_type: str) -> StoredObject:
        LocalArtifactStore("/")._path(key)  # same key rules
        uri = SCHEME + key
        if uri in self.objects and self.objects[uri] != data:
            raise FileExistsError(key)
        self.objects[uri] = data
        return StoredObject(uri=uri, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))

    async def get(self, uri: str) -> bytes:
        try:
            return self.objects[uri]
        except KeyError as exc:
            raise ArtifactNotFound(uri) from exc
