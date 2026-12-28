"""Phase 3.6: discovery status and pipeline stage follow one evaluation of the stored evidence, without a rerun."""

from __future__ import annotations

import csv
import io
import subprocess
import sys

import pytest
from sqlalchemy import func, select

from app.db.models import Company, ResearchEvidence
from app.discovery import maintenance
from test_discovery import FakeProvider, cfg, finish, install, raw, start  # noqa: F401

SITE = dict(lat=49.45, lon=11.07, website="https://werk.example", street="Teststr.", housenumber="1", postcode="90402",
            city="Nürnberg", tags={"office": "it"})
NAME = "Werkraum Software GmbH"


def discover(client, *, sources=("fake", "fake2"), name=NAME, **changes):
    """One company found by the given sources. Returns (company id, run)."""
    record = {**SITE, **changes}
    install(client, {s: FakeProvider(s, [raw(name, source=s, **record)]) for s in sources})
    run = finish(client, start(client)["id"])
    with client.app.state.session_factory() as s:
        return s.scalar(select(Company.id).where(Company.first_run_id == run["id"])), run


def state(client, cid):
    with client.app.state.session_factory() as s:
        c = s.get(Company, cid)
        return c.discovery_status, c.pipeline_stage.value


def add(client, cid, field, value, *, site=True, verification="verified", note=""):
    body = client.get(f"/api/v1/companies/{cid}").json()
    r = client.post(f"/api/v1/companies/{cid}/evidence", json={
        "field_name": field, "value_text": str(value), "source_url": "https://werk.example/about", "excerpt": f"{value} {note or field}",
        "verification_status": verification, "location_id": body["locations"][0]["id"] if site else None})
    assert r.status_code == 201, r.text
    return client.get(f"/api/v1/companies/{cid}").json()["qualification"]


def test_a_site_headcount_added_later_promotes_the_company_without_a_rerun(client):
    cid, run = discover(client)
    assert state(client, cid) == ("new", "discovered")
    before = client.get(f"/api/v1/companies/{cid}").json()["qualification"]
    assert (before["incomplete"], before["negative"]) == (["employee_count_unknown"], [])
    assert before["confirmed"] == ["industry", "location", "identity"]
    after = add(client, cid, "employees:location", 120)
    assert state(client, cid) == ("icp_match", "icp_matched")
    assert (after["icp_gate"], after["employee_count"], after["incomplete"]) == ("matched", 120, [])
    assert len(client.get("/api/v1/discovery/runs").json()) == 1  # promoted by the evidence, not by another run
    stats = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/stats").json()
    assert stats["icp"]["confirmed"] == 1
    overview = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/companies").json()["items"][0]
    assert (overview["status"], overview["employees_onsite"]) == ("icp_match", 120)


def test_a_new_verified_site_promotes_the_company_once_its_headcount_has_evidence(client):
    from app.modules.companies.service import add_evidence, add_location

    cid, _ = discover(client, street=None, housenumber=None, postcode=None)
    assert state(client, cid) == ("new", "discovered")
    with client.app.state.session_factory() as s:
        site = add_location(s, cid, label="Werk 2", street="Fabrikweg 2", postal_code="90411", city="Nürnberg",
                            latitude=49.47, longitude=11.09, location_employee_count=80).id
        s.commit()
    assert state(client, cid) == ("needs_review", "discovered")  # a bare number is no evidence
    with client.app.state.session_factory() as s:
        add_evidence(s, cid, field_name="employees:location", source_url="https://werk.example/werk2", excerpt="80 im Werk 2",
                     value_text="80", location_id=site, verification_status="verified")
        s.commit()
    assert state(client, cid) == ("icp_match", "icp_matched")


def test_partial_research_is_enriched_and_never_a_match(client):
    cid, _ = discover(client, sources=("fake",))
    q = add(client, cid, "employees:location", 120)
    assert (q["icp_gate"], q["incomplete"]) == ("needs_verification", ["identity_unconfirmed"])
    assert state(client, cid) == ("needs_review", "enriched")
    q = add(client, cid, "address", "Teststr. 1, 90402 Nürnberg")
    assert q["icp_gate"] == "matched" and state(client, cid) == ("icp_match", "icp_matched")


@pytest.mark.parametrize("field", ["employees:global", "employees:germany", "employees:regional", "employees:unspecified"])
def test_a_company_wide_count_never_promotes(client, field):
    cid, _ = discover(client)
    q = add(client, cid, field, 5000, site=False)
    assert q["incomplete"] == ["onsite_headcount_unverified"] and q["negative"] == []
    assert state(client, cid) == ("needs_review", "enriched")


@pytest.mark.parametrize("kw", [dict(verification="unknown"), dict(verification="inferred"), dict(site=False)])
def test_a_weak_or_unassigned_site_count_is_incomplete_not_negative(client, kw):
    cid, _ = discover(client)
    for value in (120, 12):  # neither proves nor rules out anything
        q = add(client, cid, "employees:location", value, **kw)
        assert (q["icp_gate"], q["incomplete"], q["negative"]) == ("needs_verification", ["onsite_headcount_unverified"], [])
    assert state(client, cid)[1] == "enriched"


def test_a_site_outside_the_radius_does_not_supply_the_headcount(client):
    from app.modules.companies.service import add_location

    cid, _ = discover(client)
    with client.app.state.session_factory() as s:
        add_location(s, cid, label="Fern", street="Weg 1", city="Munich", latitude=48.1374, longitude=11.5755, location_employee_count=900)
        s.commit()
    assert state(client, cid)[0] == "needs_review"
    assert state(client, cid)[1] != "icp_matched"


def test_a_contradiction_after_a_match_withdraws_it_but_does_not_reject(client):
    cid, _ = discover(client)
    add(client, cid, "employees:location", 120)
    q = add(client, cid, "employees:location", 12, note="colleagues at the same site")
    assert (q["icp_gate"], q["incomplete"], q["negative"]) == ("needs_verification", ["headcount_conflict"], [])
    assert state(client, cid) == ("needs_review", "enriched")


def test_a_count_below_the_minimum_is_negative_and_excludes_with_the_evidence_named(client):
    cid, _ = discover(client)
    q = add(client, cid, "employees:location", 12)
    assert (q["is_excluded"], q["negative"], q["incomplete"]) == (True, ["employee_count_below_minimum"], [])
    assert "12" in q["exclusion_reason"] and state(client, cid) == ("excluded", "discovered")


def test_one_small_site_does_not_rule_out_a_company_with_another_large_site(client):
    from app.modules.companies.service import add_location

    cid, _ = discover(client)
    with client.app.state.session_factory() as s:
        add_location(s, cid, label="Werk 2", street="Fabrikweg 2", city="Nürnberg", latitude=49.47, longitude=11.09)
        s.commit()
    q = add(client, cid, "employees:location", 12)
    assert (q["negative"], q["incomplete"]) == ([], ["onsite_headcount_unverified"])


def test_excluded_then_restored_can_still_become_a_match(client):
    cid, run = discover(client, name="Stadtbibliothek Mitte", tags={"amenity": "library"})
    assert state(client, cid) == ("excluded", "discovered")
    assert add(client, cid, "employees:location", 120)["is_excluded"]  # evidence alone never undoes an exclusion
    assert client.post(f"/api/v1/discovery/companies/{cid}/restore", json={}).status_code == 200
    assert state(client, cid) == ("needs_review", "enriched")
    r = client.post(f"/api/v1/discovery/companies/{cid}/industry", json={"industry": "technology"})
    assert r.json()["qualification"]["icp_gate"] == "matched" and state(client, cid) == ("icp_match", "icp_matched")
    finish(client, client.post(f"/api/v1/discovery/runs/{run['id']}/rerun").json()["id"])
    assert state(client, cid) == ("icp_match", "icp_matched")


def test_restoring_overrules_negative_evidence_without_making_a_match(client):
    cid, _ = discover(client)
    add(client, cid, "employees:location", 12)
    client.post(f"/api/v1/discovery/companies/{cid}/restore", json={"note": "site is growing"})
    q = client.get(f"/api/v1/companies/{cid}").json()["qualification"]
    assert (q["icp_gate"], q["negative"], q["stage"]) == ("needs_verification", ["employee_count_below_minimum"], "enriched")
    assert state(client, cid) == ("needs_review", "enriched")


def test_an_industry_correction_brings_an_excluded_company_back(client):
    cid, _ = discover(client)
    client.post(f"/api/v1/discovery/companies/{cid}/industry", json={"industry": "real_estate_construction"})
    assert state(client, cid) == ("excluded", "discovered")
    client.post(f"/api/v1/discovery/companies/{cid}/industry", json={"industry": "technology"})
    assert state(client, cid) == ("new", "discovered")
    add(client, cid, "employees:location", 120)
    client.delete(f"/api/v1/discovery/companies/{cid}/industry")  # back to the automatic value and its confidence
    assert state(client, cid) == ("icp_match", "icp_matched")


def test_reruns_and_maintenance_keep_a_promoted_company_and_all_evidence(client):
    cid, run = discover(client)
    add(client, cid, "employees:location", 120)
    count = select(func.count(ResearchEvidence.id))
    with client.app.state.session_factory() as s:
        rows = s.scalar(count)
    for _ in range(2):
        finish(client, client.post(f"/api/v1/discovery/runs/{run['id']}/rerun").json()["id"])
        assert state(client, cid) == ("icp_match", "icp_matched")
    with client.app.state.session_factory() as s:
        assert maintenance.run(s)["changes"] == [] and s.scalar(count) == rows


def test_maintenance_previews_and_applies_a_stage_correction(client):
    cid, _ = discover(client)
    add(client, cid, "employees:location", 120)
    with client.app.state.session_factory() as s:
        c = s.get(Company, cid)
        c.pipeline_stage, c.discovery_status = "discovered", "new"
        s.commit()
        listed = maintenance.run(s, commit=False)["changes"]
        s.rollback()
        assert listed[0]["changes"]["pipeline_stage"] == ["discovered", "icp_matched"]
    assert state(client, cid) == ("new", "discovered")
    with client.app.state.session_factory() as s:
        assert maintenance.run(s)["changes"] == listed


def test_a_verified_website_check_alone_is_not_research(client):
    cid, _ = discover(client)
    add(client, cid, "website_check", "reachable", site=False)
    assert state(client, cid) == ("new", "discovered")


def test_pages_and_csv_keep_confirmed_incomplete_and_negative_apart(client):
    cid, run = discover(client)
    for url in (f"/companies/{cid}", f"/companies/{cid}/drawer", f"/discovery/companies/{cid}/drawer"):
        html = client.get(url).text
        assert all(t in html for t in ("Confirmed", "Still to verify", "Contradicted by evidence", "Employee count not known")), url
    text = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/export.csv").text.lstrip("\ufeff")
    row = next(csv.DictReader(io.StringIO(text)))
    assert (row["pipeline_stage"], row["icp_confirmed"], row["icp_incomplete"], row["icp_negative"]) == (
        "discovered", "Industry; Location; Identity", "Employee count not known", "none")


def test_no_import_cycle_between_discovery_and_qualification():
    code = ("import sys, app.discovery.icp; bad = [m for m in sys.modules if m in "
            "('app.discovery.status', 'app.discovery.pipeline', 'app.modules.qualification.service')]; assert not bad, bad;"
            "import app.modules.qualification.service; "
            "bad = [m for m in sys.modules if m in ('app.discovery.status', 'app.discovery.pipeline')]; assert not bad, bad")
    codes = [code] + [f"import {m}" for m in ("app.discovery.status", "app.discovery.pipeline", "app.modules.companies.service")]
    runs = [subprocess.Popen([sys.executable, "-c", c], stderr=subprocess.PIPE, text=True) for c in codes]
    for process in runs:
        _, err = process.communicate()
        assert process.returncode == 0, err


def test_a_later_search_with_other_criteria_does_not_rejudge_companies_it_never_saw(client):
    cid, _ = discover(client)
    install(client, {"fake": FakeProvider("fake", [])})
    finish(client, start(client, industries=["logistics"], min_employees=500)["id"])
    assert client.get(f"/api/v1/companies/{cid}").json()["qualification"]["stage"] == state(client, cid)[1] == "discovered"
    add(client, cid, "employees:location", 120)
    assert state(client, cid) == ("icp_match", "icp_matched")
    with client.app.state.session_factory() as s:
        assert maintenance.run(s)["changes"] == []
