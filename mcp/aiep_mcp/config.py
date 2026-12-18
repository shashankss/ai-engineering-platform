"""MCP gateway settings (env only). The gateway is the only component holding the GitHub token."""

from __future__ import annotations

import os

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_COMMANDS = (
    "python,python3,pip,pip3,pytest,ruff,mypy,black,isort,flake8,coverage,"
    "node,npm,npx,yarn,pnpm,tsc,vitest,jest,eslint,"
    "ls,cat,head,tail,wc,find,grep,diff,echo,true,mkdir,touch,cp,mv,rm,sort,uniq,make"
)
# Refused even if someone adds them to the allow list: shells (bypass the argv policy), network and VCS tools
# (git runs only through the git tools, outside the sandbox), and privilege tools.
DENIED_COMMANDS = (
    "sh,bash,zsh,dash,ash,fish,ksh,csh,tcsh,env,xargs,nohup,timeout,"
    "git,curl,wget,ssh,scp,sftp,rsync,nc,ncat,netcat,telnet,ftp,socat,"
    "docker,podman,kubectl,sudo,su,doas,chroot,mount,umount,nsenter,unshare,chmod,chown,setcap,"
    "apt,apt-get,dpkg,yum,dnf,apk"
)


def secrets_dir() -> str | None:
    """Docker secrets (one file per setting, named like the field: /run/secrets/jwt_secret). Environment
    variables still win, so production keeps secret values out of .env and mounts them as secrets."""
    path = os.environ.get("SECRETS_DIR", "/run/secrets")
    return path if os.path.isdir(path) else None


class GatewaySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,  # an empty variable falls back to the secret file (prod overlay blanks them)
        secrets_dir=secrets_dir(),
    )

    log_level: str = "INFO"
    host: str = "0.0.0.0"  # noqa: S104 (container service)
    port: int = 8080
    public_url: str = "http://mcp-gateway:8080/mcp"

    # Verifies the per-execution tool tokens minted by the worker (shared only with the worker).
    mcp_token_secret: SecretStr = SecretStr("")
    # The worker presents this on the workspace admin API (prepare / destroy).
    mcp_admin_token: SecretStr = SecretStr("")

    # GitHub: fine-grained PAT scoped to the test repo
    # (Contents, Pull requests: write; Checks, Statuses: read).
    github_token: SecretStr = SecretStr("")
    github_api_url: str = "https://api.github.com"
    github_git_url: str = "https://github.com"  # clone/push base; a file:// path in tests
    git_allow_file_protocol: bool = False  # tests only
    git_author_name: str = "AIEP Engineering Agent"
    git_author_email: str = "aiep-agent@users.noreply.github.com"
    protected_branches: str = "main,master,develop,release"

    workspaces_root: str = "/workspaces"  # shared volume; the sandbox mounts one sub-directory of it
    gitdirs_root: str = "/gitdirs"  # git metadata, never visible to the sandbox

    sandbox_runner_url: str = "http://sandbox-runner:8080"
    sandbox_runner_token: SecretStr = SecretStr("")

    # Audit: every tool call is recorded on the platform before it runs.
    platform_internal_url: str = "http://api:8000"
    tool_audit_token: SecretStr = SecretStr("")

    allowed_commands: str = DEFAULT_COMMANDS
    max_read_bytes: int = 200_000
    max_write_bytes: int = 1_000_000
    max_command_seconds: int = 600
    output_tail_bytes: int = 16_000
    otel_exporter_otlp_endpoint: str = ""  # tracing off when empty

    def secret_values(self) -> list[str]:
        vals = [
            self.mcp_token_secret,
            self.mcp_admin_token,
            self.github_token,
            self.sandbox_runner_token,
            self.tool_audit_token,
        ]
        return [v.get_secret_value() for v in vals if len(v.get_secret_value()) >= 6]

    def protected(self) -> set[str]:
        return {b.strip() for b in self.protected_branches.split(",") if b.strip()}

    def commands(self) -> set[str]:
        denied = {c.strip() for c in DENIED_COMMANDS.split(",")}
        return {c.strip() for c in self.allowed_commands.split(",") if c.strip()} - denied
