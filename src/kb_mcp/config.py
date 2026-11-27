"""Settings from environment variables and an optional `.env` file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_ALLOWED_HOSTS = ["localhost", "127.0.0.1", "::1", "*.ts.net"]
SAVE_MODES = ("offer", "auto")


class ConfigError(ValueError):
    pass


def default_env_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "kb-mcp" / ".env"


def default_index_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "kb-mcp" / "index.sqlite"


def read_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; ignores blanks and comments, strips matching quotes."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS or host.startswith("127.")


@dataclass
class Settings:
    data_dir: Path
    token: str | None = None
    host: str = "127.0.0.1"
    port: int = 8765
    index_path: Path = field(default_factory=default_index_path)
    save_mode: str = "offer"
    rescan_interval: float = 60.0
    allowed_hosts: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_HOSTS))
    log_level: str = "info"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None, env_file: Path | None = None) -> Settings:
        if env is None:
            file_path = Path(os.environ["KB_ENV_FILE"]) if os.environ.get("KB_ENV_FILE") else env_file
            merged = read_env_file(file_path or default_env_file())
            merged.update({k: v for k, v in os.environ.items() if k.startswith("KB_")})
            env = merged

        def get(key: str) -> str | None:
            value = env.get(key)
            return value if value not in (None, "") else None

        data_dir = get("KB_DATA_DIR")
        if not data_dir:
            raise ConfigError("KB_DATA_DIR is required (folder with the Markdown files)")
        allowed = get("KB_ALLOWED_HOSTS")
        settings = cls(
            data_dir=Path(data_dir).expanduser().resolve(),
            token=get("KB_TOKEN"),
            host=get("KB_HOST") or "127.0.0.1",
            port=int(get("KB_PORT") or 8765),
            index_path=Path(get("KB_INDEX_PATH")).expanduser() if get("KB_INDEX_PATH") else default_index_path(),
            save_mode=(get("KB_SAVE_MODE") or "offer").lower(),
            rescan_interval=float(get("KB_RESCAN_INTERVAL") or 60),
            allowed_hosts=[h.strip() for h in allowed.split(",") if h.strip()] if allowed else list(DEFAULT_ALLOWED_HOSTS),
            log_level=(get("KB_LOG_LEVEL") or "info").lower(),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.save_mode not in SAVE_MODES:
            raise ConfigError(f"KB_SAVE_MODE must be one of {SAVE_MODES}, got {self.save_mode!r}")
        if not self.token and not is_loopback(self.host):
            raise ConfigError(
                f"KB_TOKEN is required when KB_HOST={self.host!r} is not a loopback address "
                "(an empty token is only allowed on 127.0.0.1/localhost/::1)"
            )
        if self.data_dir in self.index_path.parents:
            raise ConfigError("KB_INDEX_PATH must be outside KB_DATA_DIR")
        if self.rescan_interval <= 0:
            raise ConfigError("KB_RESCAN_INTERVAL must be > 0")
