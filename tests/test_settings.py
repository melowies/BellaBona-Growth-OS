from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import __version__
from app.settings import PROJECT_ROOT, Settings


def test_settings_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [
        "APP_ENV",
        "APP_HOST",
        "APP_PORT",
        "DATABASE_URL",
        "SIMULATION_MODE",
        "LOG_LEVEL",
        "LOG_DIR",
        "CONFIG_DIR",
    ]:
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)
    assert settings.app_env == "development"
    assert settings.app_host == "127.0.0.1"
    assert settings.app_port == 3001
    assert settings.database_url == "sqlite:///data/growth_os.db"
    assert settings.simulation_mode is True
    assert settings.log_level == "INFO"
    assert settings.log_dir == "logs"
    assert settings.config_dir == "config"


def test_relative_paths_resolve_against_project_root(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        log_dir="logs",
        config_dir="config",
        database_url="sqlite:///data/growth_os.db",
    )
    assert settings.resolved_log_dir == (PROJECT_ROOT / "logs").resolve()
    assert settings.resolved_config_dir == (PROJECT_ROOT / "config").resolve()
    assert settings.resolved_database_url().startswith("sqlite:///")
    assert settings.resolved_database_url().endswith("/data/growth_os.db")
    assert settings.sqlite_path() == (PROJECT_ROOT / "data" / "growth_os.db").resolve()


def test_absolute_sqlite_path_is_preserved(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "custom.db"
    settings = Settings(_env_file=None, database_url=f"sqlite:///{db_path.as_posix()}")
    assert settings.sqlite_path() == db_path.resolve()
    assert ":memory:" in Settings(_env_file=None, database_url="sqlite:///:memory:").resolved_database_url()


def test_postgres_url_passes_through(tmp_path: Path) -> None:
    url = "postgresql+psycopg://user:secret-pass@localhost:5432/growth"
    settings = Settings(_env_file=None, database_url=url)
    assert settings.resolved_database_url() == url
    assert settings.is_sqlite is False
    assert settings.sqlite_path() is None
    assert settings.safe_database_url() == "postgresql+psycopg://user:***@localhost:5432/growth"
    assert "secret-pass" not in settings.safe_database_url()


def test_safe_database_url_keeps_sqlite_without_credentials() -> None:
    settings = Settings(_env_file=None, database_url="sqlite:///data/growth_os.db")
    assert settings.safe_database_url() == settings.resolved_database_url()
    assert "***" not in settings.safe_database_url()


def test_invalid_log_level_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="VERBOSE")


def test_invalid_port_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_port=70000)


def test_app_version_exported() -> None:
    assert __version__ == "0.1.0"
    assert isinstance(datetime.now().isoformat(), str)
