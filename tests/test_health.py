from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app import __version__
from app.settings import Settings


def test_health_returns_200_with_status_payload(client: TestClient, test_settings: Settings) -> None:
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["db"] == "ok"
    assert payload["version"] == __version__
    assert payload["environment"] == "test"
    assert payload["simulation_mode"] is True
    parsed_time = datetime.fromisoformat(payload["time"])
    assert parsed_time.tzinfo is not None
    assert response.headers.get("X-Request-ID")


def test_health_echoes_request_id(client: TestClient) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": "req-123"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "req-123"


def test_health_reports_simulation_mode_flag(tmp_path: Path) -> None:
    from app.main import create_app

    settings = Settings(
        _env_file=None,
        app_env="test",
        simulation_mode=False,
        database_url=f"sqlite:///{(tmp_path / 'flag.db').as_posix()}",
        log_dir=str(tmp_path / "logs"),
        log_level="INFO",
    )
    app = create_app(settings)
    with TestClient(app) as local_client:
        payload = local_client.get("/api/v1/health").json()
    assert payload["simulation_mode"] is False


def test_request_logging_writes_app_log(client: TestClient, test_settings: Settings) -> None:
    response = client.get("/api/v1/health", headers={"X-Request-ID": "log-check"})
    assert response.status_code == 200
    log_file = test_settings.resolved_log_dir / "app.log"
    assert log_file.is_file()
    content = log_file.read_text(encoding="utf-8")
    assert "log-check" in content
    assert "/api/v1/health" in content


def test_api_error_shape_for_unknown_route(client: TestClient) -> None:
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    payload = response.json()
    assert payload["code"] == "not_found"
    assert "detail" in payload


def test_openapi_and_docs_available(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200
