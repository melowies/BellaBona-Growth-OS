from __future__ import annotations

import re
from pathlib import Path

from app.db.session import create_session_factory
from app.modules.campaigns.service import get_campaign

APP_DIR = Path(__file__).resolve().parent.parent / "app"


def test_switching_city_changes_campaign_without_code(client):
    cities = {c["key"]: c for c in client.get("/api/v1/config/cities").json()["cities"]}
    berlin = client.post("/api/v1/campaigns", json={"city": "berlin"}).json()
    hamburg = client.post("/api/v1/campaigns", json={"city": "hamburg"}).json()
    assert berlin["radius_km"] == cities["berlin"]["search_radius_km"]
    assert hamburg["radius_km"] == cities["hamburg"]["search_radius_km"]
    assert berlin["city"] == "berlin" and hamburg["city"] == "hamburg"

    # config_snapshot is not part of the API response, so read the stored row.
    with create_session_factory(client.app.state.engine)() as session:
        for created in (berlin, hamburg):
            snapshot = get_campaign(session, created["id"]).config_snapshot
            assert snapshot["city"]["key"] == created["city"]
            assert snapshot["city"]["search_radius_km"] == created["radius_km"]


def test_no_city_literal_in_python_logic():
    pattern = re.compile(r"nuremberg|n[uü]rnberg", re.IGNORECASE)
    offenders = [str(p.relative_to(APP_DIR)) for p in APP_DIR.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []
