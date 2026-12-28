from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_VALID_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET"}
_SQLITE_PREFIX = "sqlite:///"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = Field(default=3001, ge=1, le=65535)
    database_url: str = "sqlite:///data/growth_os.db"
    simulation_mode: bool = True
    log_level: str = "INFO"
    log_dir: str = "logs"
    config_dir: str = "config"

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in _VALID_LOG_LEVELS:
            raise ValueError(f"Unsupported LOG_LEVEL '{value}'. Use one of: {', '.join(sorted(_VALID_LOG_LEVELS))}")
        return normalized

    @property
    def project_root(self) -> Path:
        return PROJECT_ROOT

    @property
    def resolved_log_dir(self) -> Path:
        return self._resolve_path(self.log_dir)

    @property
    def resolved_config_dir(self) -> Path:
        return self._resolve_path(self.config_dir)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @staticmethod
    def _resolve_path(value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    def resolved_database_url(self) -> str:
        if not self.database_url.startswith(_SQLITE_PREFIX):
            return self.database_url
        raw = self.database_url[len(_SQLITE_PREFIX):]
        if raw == ":memory:" or raw.startswith("file:"):
            return self.database_url
        path = Path(raw)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return f"{_SQLITE_PREFIX}{path.resolve().as_posix()}"

    def sqlite_path(self) -> Path | None:
        if not self.is_sqlite or not self.database_url.startswith(_SQLITE_PREFIX):
            return None
        raw = self.database_url[len(_SQLITE_PREFIX):]
        if raw == ":memory:" or raw.startswith("file:"):
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    def safe_database_url(self) -> str:
        resolved = self.resolved_database_url()
        if "://" not in resolved:
            return resolved
        parts = urlsplit(resolved)
        if parts.password is None:
            return resolved
        username = parts.username or ""
        host = parts.hostname or ""
        if parts.port is not None:
            host = f"{host}:{parts.port}"
        netloc = f"{username}:***@{host}" if username else f":***@{host}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


@lru_cache
def get_settings() -> Settings:
    return Settings()
