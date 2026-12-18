"""One locked-down container per workspace.

The container sees only its own workspace directory (a sub-path of the shared workspaces volume) at
/workspace.
It runs as a non-root user with a read-only root filesystem, no capabilities, no-new-privileges, CPU/memory/
process limits, and sits on an internal network whose only way out is the allow-list egress proxy. It never
gets the Docker socket, host paths or credentials. Git and GitHub operations happen in the MCP gateway.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import structlog

from aiep_sandbox.config import SandboxSettings
from aiep_sandbox.docker import DockerClient, DockerError, ExecResult

log = structlog.get_logger(__name__)
WORKSPACE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
LABEL = "aiep.workspace"
WORKDIR = "/workspace"


class InvalidWorkspace(ValueError):
    pass


def container_name(workspace_id: str) -> str:
    if not WORKSPACE_ID.match(workspace_id):
        raise InvalidWorkspace("workspace id must match [a-z0-9][a-z0-9-]{0,63}")
    return f"aiep-ws-{workspace_id}"


def container_spec(s: SandboxSettings, workspace_id: str, now: float | None = None) -> dict[str, Any]:
    proxy = s.sandbox_proxy_url
    env = {
        "HOME": "/tmp",
        "HTTP_PROXY": proxy,
        "HTTPS_PROXY": proxy,
        "http_proxy": proxy,
        "https_proxy": proxy,
        "NO_PROXY": "",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUSERBASE": "/tmp/.local",
    }
    return {
        "Image": s.sandbox_image,
        "Cmd": ["sleep", "infinity"],
        "User": s.sandbox_user,
        "WorkingDir": WORKDIR,
        "Env": [f"{k}={v}" for k, v in env.items()],
        "Labels": {LABEL: workspace_id, "aiep.created": str(int(now if now is not None else time.time()))},
        "NetworkDisabled": False,
        "HostConfig": {
            "Mounts": [
                {
                    "Type": "volume",
                    "Source": s.sandbox_volume,
                    "Target": WORKDIR,
                    "VolumeOptions": {"Subpath": workspace_id, "NoCopy": True},
                }
            ],
            "Binds": [],
            "ReadonlyRootfs": True,
            "Tmpfs": {"/tmp": f"rw,nosuid,nodev,size={s.sandbox_tmp_mb}m,mode=1777"},
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "Privileged": False,
            "PidsLimit": s.sandbox_pids_limit,
            "Memory": s.sandbox_memory_mb * 1024 * 1024,
            "MemorySwap": s.sandbox_memory_mb * 1024 * 1024,
            "NanoCpus": int(s.sandbox_cpus * 1e9),
            "NetworkMode": s.sandbox_network,
            "Init": True,
            "IpcMode": "private",
            "RestartPolicy": {"Name": "no"},
            **({"Runtime": s.sandbox_runtime} if s.sandbox_runtime else {}),
        },
    }


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    duration_ms: int
    timed_out: bool


class SandboxRunner:
    def __init__(self, docker: DockerClient, settings: SandboxSettings) -> None:
        self.docker = docker
        self.s = settings

    async def ensure(self, workspace_id: str) -> str:
        """Create and start the workspace container if needed. Idempotent."""
        name = container_name(workspace_id)
        info = await self.docker.inspect(name)
        if info is None:
            try:
                await self.docker.create(name, container_spec(self.s, workspace_id))
                log.info("sandbox_created", workspace_id=workspace_id)
            except DockerError as exc:
                if exc.status != 409:  # created concurrently
                    raise
            info = await self.docker.inspect(name)
        if info is not None and not (info.get("State") or {}).get("Running"):
            await self.docker.start(name)
        return name

    async def run(
        self, workspace_id: str, argv: list[str], *, cwd: str = WORKDIR, timeout: int = 300
    ) -> CommandResult:
        if not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError("argv must be a non-empty list of non-empty strings")
        if not (cwd == WORKDIR or cwd.startswith(WORKDIR + "/")) or ".." in cwd.split("/"):
            raise ValueError("cwd must be inside /workspace")
        timeout = max(1, min(timeout, self.s.command_timeout_max_seconds))
        name = await self.ensure(workspace_id)
        started = time.monotonic()
        # `timeout -s KILL` (coreutils) ends runaway commands inside the container; 137 means killed.
        res: ExecResult = await self.docker.exec(
            name,
            ["timeout", "-s", "KILL", str(timeout), *argv],
            cwd=cwd,
            timeout=timeout,
            limit=self.s.output_limit_bytes,
        )
        duration = int((time.monotonic() - started) * 1000)
        timed_out = res.exit_code in (124, 137) and duration >= timeout * 1000 - 500
        log.info(
            "sandbox_exec",
            workspace_id=workspace_id,
            cmd=argv[0],
            exit_code=res.exit_code,
            duration_ms=duration,
        )
        return CommandResult(res.exit_code, res.stdout, res.stderr, res.truncated, duration, timed_out)

    async def destroy(self, workspace_id: str) -> bool:
        removed = await self.docker.remove(container_name(workspace_id))
        if removed:
            log.info("sandbox_removed", workspace_id=workspace_id)
        return removed

    async def reap(self, now: float | None = None) -> int:
        """Remove workspace containers older than the TTL."""
        now = now if now is not None else time.time()
        removed = 0
        for c in await self.docker.list_containers(LABEL):
            labels = c.get("Labels") or {}
            created = int(labels.get("aiep.created") or c.get("Created") or 0)
            if now - created > self.s.sandbox_ttl_seconds:
                ws = labels.get(LABEL, "")
                if WORKSPACE_ID.match(ws) and await self.destroy(ws):
                    removed += 1
        return removed
