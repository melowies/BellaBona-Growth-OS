"""Phase 3 discovery engine tests.

Deterministic fixtures only: fake providers and an httpx mock transport. Nothing here touches the
network. Real-network checks live in scripts/ and are run by hand.
"""

from __future__ import annotations

import threading
import time

import httpx
import pytest
from sqlalchemy import select

from app.db.models import Campaign, Company
from app.db.models.company import CompanyLocation
from app.db.models.discovery import DiscoveryRun
from app.discovery.config import load_discovery_config
from app.discovery.geo import haversine_km, is_reliable_coordinate, within_radius
from app.discovery.http import DiscoveryInterrupted, FetchError, PoliteHttp
from app.discovery.normalize import (
    address_key,
    canonical_domain,
    fold_german,
    name_similarity,
    normalize_city,
    normalize_name,
    normalize_postcode,
    normalize_street,
)
from app.discovery.pipeline import Criteria, Deduper, Dropped, Prepared, prepare
from app.discovery.service import csv_safe
from app.discovery.types import ProviderResult, ProviderUnavailable, RawCandidate
from app.settings import Settings

CENTER = (49.4521, 11.0767)  # test fixture only; the engine reads city centres from config


@pytest.fixture(scope="module")
def cfg():
    from app.settings import get_settings

    return load_discovery_config(get_settings())


def raw(name, **kw) -> RawCandidate:
    base = dict(source="fake", source_id=name, source_url=f"https://example.org/{name}", name=name)
    base.update(kw)
    return RawCandidate(**base)


def prep(cfg, candidate, criteria=None, city="nuernberg"):
    return prepare(candidate, center=CENTER, criteria=criteria or Criteria(), cfg=cfg, city_norm=city)


# ------------------------------------------------------------------ normalization
def test_german_folding_and_legal_suffixes(cfg):
    assert fold_german("Königstraße Nürnberg") == "koenigstrasse nuernberg"
    suffixes = set(cfg.legal_suffixes)
    assert normalize_name("Siemens Healthineers AG", suffixes) == "siemens healthineers"
    assert normalize_name("Müller & Söhne GmbH & Co. KG", suffixes) == normalize_name("Mueller & Soehne", suffixes)


def test_city_aliases_come_from_config(cfg):
    assert normalize_city("Nürnberg") == normalize_city("Nuernberg") == normalize_city("Nuremberg")
    assert normalize_city("Stadt Nürnberg (Mittelfranken)") == normalize_city("Nürnberg")


def test_german_address_normalization():
    assert normalize_street("Königstr.", "12 a") == "koenigstrasse 12a"
    assert normalize_postcode("D-90402 Nürnberg") == "90402"
    assert normalize_postcode("9040") is None
    assert address_key("Königstr.", "90402", "Nürnberg", "12a") == address_key("Königstraße", "90402", "Nuernberg", "12 A")


def test_canonical_domain_strips_www_and_blocks_aggregators():
    blocked = {"facebook.com", "linkedin.com"}
    assert canonical_domain("https://www.Beispiel-AG.de/kontakt?x=1", blocked) == "beispiel-ag.de"
    assert canonical_domain("https://www.facebook.com/beispiel", blocked) is None


# --------------------------------------------------------------------------- geo
def test_haversine_and_radius():
    assert haversine_km(49.4521, 11.0767, 49.4521, 11.0767) == pytest.approx(0, abs=1e-6)
    erlangen = haversine_km(49.4521, 11.0767, 49.5897, 11.0078)
    assert 15 < erlangen < 18
    assert within_radius(49.5897, 11.0078, *CENTER, 25)
    assert not within_radius(49.5897, 11.0078, *CENTER, 10)


def test_unreliable_coordinates_rejected():
    assert not is_reliable_coordinate(None, None)
    assert not is_reliable_coordinate(0, 0)
    assert not is_reliable_coordinate(95, 11)
    assert not is_reliable_coordinate(40.7, -74.0)  # outside Germany
    assert is_reliable_coordinate(49.4521, 11.0767)


def test_radius_filter_in_prepare(cfg):
    near = prep(cfg, raw("Nahe Software GmbH", lat=49.46, lon=11.08, categories=["it"], tags={"office": "it"}))
    far = prep(cfg, raw("Ferne Software GmbH", lat=52.52, lon=13.40, tags={"office": "it"}))
    assert isinstance(near, Prepared) and near.distance_km is not None and near.distance_km < 2
    assert isinstance(far, Dropped) and far.reason == "outside_radius"


def test_missing_coordinates_kept_only_with_matching_city(cfg):
    kept = prep(cfg, raw("Adresse GmbH", city="Nürnberg", tags={"office": "company"}))
    dropped = prep(cfg, raw("Irgendwo GmbH", city="Hamburg", tags={"office": "company"}))
    assert isinstance(kept, Prepared) and not kept.coord_ok
    assert isinstance(dropped, Dropped)


# ------------------------------------------------------ relevance and missing data
def test_unknown_employees_are_not_excluded(cfg):
    p = prep(cfg, raw("Datenwerk GmbH", lat=49.45, lon=11.07, website="https://datenwerk.example", tags={"office": "it"}))
    assert isinstance(p, Prepared) and not p.excluded and p.raw.employees is None


def test_small_published_headcount_is_excluded_but_kept(client):
    """The below-minimum rule is company level: the record is persisted and then excluded with a reason."""
    small = raw("Kleinbau Software GmbH", lat=49.45, lon=11.07, employees=12, employees_scope="location",
                website="https://kleinbau.example", tags={"office": "it"}, street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg")
    install(client, {"fake": FakeProvider("fake", [small])})
    run = finish(client, start(client)["id"])
    sf = client.app.state.session_factory
    with sf() as s:
        company = s.scalar(select(Company).where(Company.first_run_id == run["id"]))
        assert company.discovery_status == "excluded" and company.exclusion_category == "below_minimum"
        assert "below the minimum" in company.exclusion_reason


def test_irrelevant_businesses_excluded(cfg):
    for name in ("Pizzeria Roma", "Café Central", "Geldautomat Sparkasse"):
        p = prep(cfg, raw(name, lat=49.45, lon=11.07, tags={"amenity": "restaurant"}))
        assert isinstance(p, Dropped) or p.excluded, name


# -------------------------------------------------------------------- dedupe
def test_duplicates_across_sources_merge(cfg):
    d = Deduper(cfg)
    a = prep(cfg, raw("Beispiel Software GmbH", source="osm", website="https://www.beispiel-software.de", lat=49.45, lon=11.07, tags={"office": "it"}))
    b = prep(cfg, raw("Beispiel Software", source="wikidata", website="https://beispiel-software.de/impressum", lat=49.451, lon=11.071))
    g1, dup1, _ = d.add(a)
    g2, dup2, reason = d.add(b)
    assert not dup1 and dup2 and g1 is g2 and reason
    assert len(d.groups) == 1 and len(g1.members) == 2


def test_shared_parent_domain_alone_does_not_merge(cfg):
    d = Deduper(cfg)
    a = prep(cfg, raw("Konzern Alpha Vertrieb GmbH", website="https://konzern.example", lat=49.45, lon=11.07, tags={"office": "company"}))
    b = prep(cfg, raw("Zeta Pharma Forschung GmbH", website="https://konzern.example", lat=49.40, lon=11.00, tags={"office": "company"}))
    d.add(a)
    _, dup, _ = d.add(b)
    assert not dup and len(d.groups) == 2


def test_name_similarity_bounds():
    assert name_similarity("datev", "datev") == 1.0
    assert name_similarity("datev", "siemens") < 0.5


# ---------------------------------------------------------------- csv safety
@pytest.mark.parametrize("value", ["=HYPERLINK(\"http://x\")", "+49 911", "-1+1", "@SUM(A1)", "\tcmd"])
def test_csv_formula_injection_prefixed(value):
    assert str(csv_safe(value)).startswith("'")


def test_csv_safe_leaves_normal_values():
    assert csv_safe("Müller & Söhne GmbH") == "Müller & Söhne GmbH"
    assert csv_safe(42) == 42


# --------------------------------------------------- http: backoff, cache, robots
def _http(handler, *, session_factory=None, sleeps=None, should_stop=None, max_retries=2):
    from app.discovery.config import HttpConfig

    cfg = HttpConfig(user_agent="TestBot/1.0", timeout_seconds=2, max_retries=max_retries, backoff_base_seconds=1.0,
                     backoff_max_seconds=8, default_min_interval_seconds=0, cache_ttl_hours=1)
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return PoliteHttp(cfg, session_factory=session_factory, client=client, sleep=(lambda s: sleeps.append(s)) if sleeps is not None else (lambda s: None),
                      should_stop=should_stop, jitter=False)


def test_retries_with_exponential_backoff_then_succeeds():
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, text="ok")

    http = _http(handler, sleeps=sleeps)
    assert http.get("https://example.org/x", cache=False).text == "ok"
    assert len(calls) == 3
    assert http.stats.retries == 2
    assert sum(sleeps) == pytest.approx(1.0 + 2.0, abs=0.01)  # 1s then 2s


def test_failure_raises_after_retries_and_counts():
    http = _http(lambda r: httpx.Response(500), max_retries=1)
    with pytest.raises(FetchError):
        http.get("https://example.org/x", cache=False)
    assert http.stats.failures == 1 and http.stats.requests == 2


def test_client_errors_are_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(404)

    http = _http(handler)
    with pytest.raises(FetchError):
        http.get("https://example.org/x", cache=False)
    assert len(calls) == 1


def test_response_cache_avoids_second_request(client):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, text="payload")

    sf = client.app.state.session_factory
    http = _http(handler, session_factory=sf)
    assert http.get("https://example.org/cache").text == "payload"
    second = http.get("https://example.org/cache")
    assert second.text == "payload" and second.from_cache
    assert len(calls) == 1 and http.stats.cache_hits == 1


def test_robots_disallow_is_respected_and_does_not_deadlock():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")
        return httpx.Response(200, text="page")

    http = _http(handler)
    done = {}

    def work():
        done["blocked"] = http.robots_allows("https://example.org/private/x")
        done["allowed"] = http.robots_allows("https://example.org/public")

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "robots check deadlocked"
    assert done == {"blocked": False, "allowed": True}
    assert http.stats.robots_blocked == 1


def test_cancellation_interrupts_backoff_wait():
    stop = {"v": False}

    def handler(request):
        stop["v"] = True
        return httpx.Response(503)

    http = _http(handler, should_stop=lambda: stop["v"])
    with pytest.raises(DiscoveryInterrupted):
        http.get("https://example.org/x", cache=False)


# ------------------------------------------------------- engine (fake providers)
class FakeProvider:
    def __init__(self, key, candidates=None, fail=None):
        self.key, self.label = key, key.title()
        self._candidates, self._fail = candidates or [], fail

    def discover(self, ctx):
        ctx.checkpoint()
        if self._fail:
            raise ProviderUnavailable(self._fail)
        return ProviderResult(provider=self.key, candidates=list(self._candidates), requests=1)


def companies(n, prefix="Firma", source="fake", lat=49.45, lon=11.07, **kw):
    return [
        raw(f"{prefix} {chr(65 + i // 26)}{chr(65 + i % 26)} Software GmbH", source=source, lat=lat + i * 0.0003, lon=lon,
            street="Teststr.", housenumber=str(i + 1), postcode="90402", city="Nürnberg", website=f"https://{prefix.lower()}{i}.example",
            tags={"office": "it"}, **kw)
        for i in range(n)
    ]


def install(client, providers):
    from app.discovery.config import ProviderSettings

    manager = client.app.state.discovery
    manager.cfg = manager.cfg.model_copy(deep=True)  # never mutate the cached shared config
    for key in providers:
        manager.cfg.providers[key] = ProviderSettings(enabled=True, label=key.title(), min_interval_seconds=0)
    manager.provider_factory = lambda cfg: providers
    manager.website_enabled = False
    return manager


def start(client, city="nuremberg", **body):
    payload = {"city": city, "radius_km": 25, "min_employees": 50, "target": 5, **body}
    r = client.post("/api/v1/discovery/runs", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def finish(client, run_id, timeout=30):
    assert client.app.state.discovery.join(run_id, timeout), "run did not finish"
    return client.get(f"/api/v1/discovery/runs/{run_id}").json()


def test_run_persists_real_candidates_and_counts(client):
    install(client, {"fake": FakeProvider("fake", companies(8))})
    run = finish(client, start(client)["id"])
    assert run["status"] == "completed"
    assert run["counters"]["raw"] == 8 and run["counters"]["inserted"] == 8
    assert run["target_reached"]
    # The website verification stage is switched off in this fixture, so not every source was searched.
    assert run["sources_exhausted"] is False
    rows = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/companies?page_size=50").json()
    assert rows["total"] == 8
    sf = client.app.state.session_factory
    with sf() as s:
        cs = s.scalars(select(Company).where(Company.first_run_id == run["id"])).all()
        assert len(cs) == 8
        # Discoveries are never qualified leads and are never simulated.
        assert all(c.is_simulated is False for c in cs)
        assert all(str(c.pipeline_stage).lower().endswith("discovered") for c in cs)
        assert all(c.employee_info is None or c.discovery_status != "icp_match" for c in cs)


def test_unknown_employees_marked_needs_enrichment(client):
    install(client, {"fake": FakeProvider("fake", companies(3))})
    run = finish(client, start(client)["id"])
    summary = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/summary").json()
    assert summary["needs_enrichment"] == 3 and summary["by_status"].get("icp_match", 0) == 0


def test_provider_failure_is_isolated_and_partial_results_kept(client):
    install(client, {"good": FakeProvider("good", companies(4)), "bad": FakeProvider("bad", fail="endpoint down")})
    run = finish(client, start(client)["id"])
    assert run["status"] == "completed_with_errors"
    assert run["providers"]["good"]["status"] == "succeeded"
    assert run["providers"]["bad"]["status"] == "failed" and "endpoint down" in run["providers"]["bad"]["error"]
    assert run["counters"]["inserted"] == 4


def test_retry_failed_provider_only_reruns_failed_one(client):
    bad = FakeProvider("bad", fail="down")
    install(client, {"good": FakeProvider("good", companies(3)), "bad": bad})
    run = finish(client, start(client)["id"])
    assert run["providers"]["bad"]["status"] == "failed"
    bad._fail, bad._candidates = None, companies(2, prefix="Spaet", source="bad")
    r = client.post(f"/api/v1/discovery/runs/{run['id']}/retry-failed")
    assert r.status_code == 200 and r.json()["providers"] == ["bad"]
    again = finish(client, run["id"])
    assert again["providers"]["bad"]["status"] == "succeeded"
    assert again["counters"]["inserted"] == 5 and again["counters"]["raw"] == 5


def test_rerun_is_idempotent(client):
    install(client, {"fake": FakeProvider("fake", companies(6))})
    first = finish(client, start(client)["id"])
    second_id = client.post(f"/api/v1/discovery/runs/{first['id']}/rerun").json()["id"]
    second = finish(client, second_id)
    cid = first["campaign_id"]
    assert client.get(f"/api/v1/discovery/campaigns/{cid}/companies?page_size=50").json()["total"] == 6
    sf = client.app.state.session_factory
    with sf() as s:
        assert s.query(Company).count() == 6
        assert s.query(CompanyLocation).count() == 6
    assert second["counters"]["inserted"] == 0 and second["counters"]["updated"] == 6


def test_retry_is_refused_while_another_run_of_the_campaign_is_active(client):
    install(client, {"bad": FakeProvider("bad", fail="down")})
    old = finish(client, start(client)["id"])
    install(client, {"bad": FakeProvider("bad", companies(2)), "slow": SlowProvider()})
    active = start(client)["id"]
    r = client.post(f"/api/v1/discovery/runs/{old['id']}/retry-failed")
    unchanged = client.get(f"/api/v1/discovery/runs/{old['id']}").json()
    client.post(f"/api/v1/discovery/runs/{active}/cancel")
    finish(client, active, timeout=15)
    finish(client, old["id"], timeout=15)
    assert r.status_code == 409 and f"#{active}" in r.json()["detail"]
    assert unchanged["status"] == old["status"]
    assert client.post(f"/api/v1/discovery/runs/{old['id']}/retry-failed").status_code == 200
    finish(client, old["id"])


class SlowProvider:
    key, label = "slow", "Slow"

    def discover(self, ctx):
        for _ in range(400):
            ctx.checkpoint()
            time.sleep(0.02)
        return ProviderResult(provider="slow", candidates=companies(3))


def test_cancel_stops_run_and_keeps_status(client):
    install(client, {"slow": SlowProvider()})
    run_id = start(client)["id"]
    time.sleep(0.3)
    assert client.post(f"/api/v1/discovery/runs/{run_id}/cancel").status_code == 200
    run = finish(client, run_id, timeout=15)
    assert run["status"] == "cancelled"


def test_pause_and_resume(client):
    install(client, {"slow": SlowProvider()})
    run_id = start(client)["id"]
    time.sleep(0.3)
    assert client.post(f"/api/v1/discovery/runs/{run_id}/pause").status_code == 200
    deadline = time.time() + 10
    status = None
    while time.time() < deadline:
        status = client.get(f"/api/v1/discovery/runs/{run_id}").json()["status"]
        if status == "paused":
            break
        time.sleep(0.1)
    assert status == "paused"
    assert client.post(f"/api/v1/discovery/runs/{run_id}/resume").status_code == 200
    client.post(f"/api/v1/discovery/runs/{run_id}/cancel")
    finish(client, run_id, timeout=15)


def test_second_run_for_same_campaign_is_rejected_while_active(client):
    install(client, {"slow": SlowProvider()})
    run_id = start(client)["id"]
    time.sleep(0.2)
    r = client.post("/api/v1/discovery/runs", json={"city": "nuremberg"})
    assert r.status_code == 409
    client.post(f"/api/v1/discovery/runs/{run_id}/cancel")
    finish(client, run_id, timeout=15)


def test_campaigns_are_isolated_per_city(client):
    install(client, {"fake": FakeProvider("fake", companies(4))})
    nbg = finish(client, start(client, "nuremberg")["id"])
    install(client, {"fake": FakeProvider("fake", companies(2, prefix="Hanse", lat=53.55, lon=9.99))})
    ham = finish(client, start(client, "hamburg")["id"])
    assert nbg["campaign_id"] != ham["campaign_id"]
    sf = client.app.state.session_factory
    with sf() as s:
        assert s.query(Company).filter(Company.campaign_id == nbg["campaign_id"]).count() == 4
        assert s.query(Company).filter(Company.campaign_id == ham["campaign_id"]).count() == 2
        assert {c.city for c in s.scalars(select(Campaign))} >= {"nuremberg", "hamburg"}
    state = client.get("/api/v1/discovery/state?city=hamburg").json()
    assert state["campaign"]["id"] == ham["campaign_id"]


def test_csv_export_utf8_bom_and_evidence(client):
    install(client, {"fake": FakeProvider("fake", [raw("=Böse Müller GmbH", lat=49.45, lon=11.07, website="https://boese.example", tags={"office": "it"}, city="Nürnberg")])})
    run = finish(client, start(client)["id"])
    r = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/export.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.content.startswith(b"\xef\xbb\xbf")
    text = r.content.decode("utf-8-sig")
    assert "'=Böse Müller GmbH" in text  # formula injection neutralised, umlaut preserved
    assert "https://example.org/" in text  # evidence URL present
    assert "unknown" in text  # missing values are written as unknown, never guessed


def test_discovery_never_sends_or_qualifies(client):
    install(client, {"fake": FakeProvider("fake", companies(5))})
    run = finish(client, start(client)["id"])
    assert client.app.state.settings.simulation_mode is True
    from app.db.models.outreach import OutreachMessage as Message

    sf = client.app.state.session_factory
    with sf() as s:
        assert s.query(Message).count() == 0
        stages = {str(c.pipeline_stage) for c in s.scalars(select(Company))}
        assert not any("qualified" in st.lower() and "discovered" not in st.lower() for st in stages)
    assert run["counters"]["inserted"] == 5


def test_unknown_industry_group_rejected(client):
    r = client.post("/api/v1/discovery/runs", json={"city": "nuremberg", "industries": ["nonsense"]})
    assert r.status_code == 422


def test_new_city_requires_no_code_change(client):
    cities = {c["key"] for c in client.get("/api/v1/discovery/config").json()["cities"]}
    assert {"nuremberg", "berlin", "hamburg"} <= cities


def test_branches_in_one_city_become_locations_of_one_company(client):
    a = raw("Alpha Netzwerk GmbH", street="Hafenstr.", housenumber="1", postcode="90451", city="Nürnberg", lat=49.42, lon=11.05, tags={"office": "it"}, website="https://alpha-netz.example")
    b = raw("Alpha Netzwerk GmbH", street="Industriering", housenumber="9", postcode="90471", city="Nürnberg", lat=49.40, lon=11.12, tags={"office": "it"}, website="https://alpha-netz.example")
    install(client, {"fake": FakeProvider("fake", [a, b])})
    run = finish(client, start(client)["id"])
    sf = client.app.state.session_factory
    with sf() as s:
        cs = s.scalars(select(Company).where(Company.first_run_id == run["id"])).all()
        assert len(cs) == 1
        assert s.query(CompanyLocation).filter(CompanyLocation.company_id == cs[0].id).count() == 2
