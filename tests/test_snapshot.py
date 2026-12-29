"""Company rows are built once and reused, but never after the database changed."""

import csv
import io
import sqlite3
import threading
import time

from sqlalchemy import select

from app.core.config_loader import load_config
from app.db.models import Campaign, Company
from app.db.models.enums import VerificationStatus
from app.discovery import service
from app.discovery.snapshot import SnapshotCache


def _company(name: str, campaign_id: int = 1) -> Company:
    return Company(campaign_id=campaign_id, name=name, dedupe_key=name, city="Nuremberg", country="Germany", industry="industrial", discovery_status="new",
                   verification_status=VerificationStatus.UNKNOWN, source_url="https://example.test/")


def _names(client) -> list[str]:
    text = client.get("/api/v1/discovery/campaigns/1/export.csv").text.lstrip("\ufeff")
    return sorted(r["name"] for r in csv.DictReader(io.StringIO(text)))


def _add(client, *names: str) -> None:
    with client.app.state.session_factory() as session:
        session.add_all([_company(n) for n in names])
        session.commit()


def test_rows_are_built_once_for_list_map_page_and_export(client, monkeypatch):
    _add(client, "Alpha GmbH", "Beta GmbH")
    built = []
    original = service._build_rows
    monkeypatch.setattr(service, "_build_rows", lambda *a: built.append(1) or original(*a))
    for path in ("companies", "map", "export.csv", "companies?q=alpha"):
        assert client.get(f"/api/v1/discovery/campaigns/1/{path}").status_code == 200
    assert "Alpha GmbH" in client.get("/companies").text
    assert len(built) == 1


def test_every_commit_is_visible_in_the_next_export(client):
    _add(client, "Alpha GmbH")
    assert _names(client) == ["Alpha GmbH"]
    _add(client, "Beta GmbH")
    assert _names(client) == ["Alpha GmbH", "Beta GmbH"]
    with client.app.state.session_factory() as session:
        session.scalar(select(Company).where(Company.name == "Beta GmbH")).name = "Gamma GmbH"
        session.commit()
    assert _names(client) == ["Alpha GmbH", "Gamma GmbH"]


def test_a_change_by_another_program_is_seen(client, tmp_path):
    _add(client, "Alpha GmbH")
    assert _names(client) == ["Alpha GmbH"]
    other = sqlite3.connect(tmp_path / "test.db")
    other.execute("UPDATE companies SET name = 'Renamed GmbH'")
    other.commit()
    other.close()
    assert _names(client) == ["Renamed GmbH"]


def test_unsaved_changes_are_not_shared(client):
    _add(client, "Alpha GmbH")
    config = load_config()
    with client.app.state.session_factory() as session:
        campaign = session.get(Campaign, 1)
        service.load_company_rows(session, config, campaign.id)
        session.add(_company("Draft GmbH"))
        service.load_company_rows(session, config, campaign.id)
        session.rollback()
    assert _names(client) == ["Alpha GmbH"]


def test_simultaneous_requests_wait_for_one_build(client):
    cache, builds = SnapshotCache(client.app.state.engine), []

    def build():
        builds.append(1)
        time.sleep(0.1)
        return "rows"

    threads = [threading.Thread(target=cache.get, args=("key", build)) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(builds) == 1
    cache.close()
    assert cache.get("key", build) == "rows" and len(builds) == 2  # nothing survives a closed connection


def test_a_commit_during_a_build_makes_its_result_outdated(client):
    cache, builds = SnapshotCache(client.app.state.engine), []

    def build():
        builds.append(1)
        if len(builds) == 1:
            _add(client, "Late GmbH")
        return len(builds)

    assert cache.get("key", build) == 1
    assert cache.get("key", build) == 2
    assert cache.get("key", build) == 2
