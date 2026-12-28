from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import Settings

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        app_host="127.0.0.1",
        app_port=3001,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        simulation_mode=True,
        log_level="INFO",
        log_dir=str(tmp_path / "logs"),
        config_dir=str(PROJECT_ROOT / "config"),
    )


@pytest.fixture
def client(test_settings: Settings):
    app = create_app(test_settings)
    with TestClient(app) as test_client:
        yield test_client
