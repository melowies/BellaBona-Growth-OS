"""Phase 3.6 leftovers: space-separated headcounts, companies mapped as buildings, and the manual restore note."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import maintenance
from app.discovery.classify import classify
from app.discovery.pipeline import add_evidence_row
from app.discovery.website import extract_employees, parse_page
from test_discovery import cfg, raw  # noqa: F401
from test_discovery_integrity import excluded_category
from test_stage_promotion import add, discover, state


# ------------------------------------------------------------ thousands separators
@pytest.mark.parametrize("space", [" ", "\xa0", "\u2007", "\u2009", "\u202f"])
def test_a_space_separated_headcount_is_read_in_full(space):
    assert extract_employees(f"Wir beschäftigen rund 1{space}500 Mitarbeiter.")[0] == 1500
    assert extract_employees(f"Heute sind wir 12{space}500 Mitarbeitende.")[0] == 12500


@pytest.mark.parametrize("text", [
    "Seit 25 Jahren 1 500 Mitarbeiter", "3 Standorte 1 500 Mitarbeiter", "2024 1 500 Mitarbeiter", "Gegründet 1998 1 500 Mitarbeiter",
])
def test_a_number_that_belongs_to_the_words_before_does_not_cut_the_count(text):
    assert extract_employees(text)[0] == 1500


def test_html_spaces_are_read_in_full():
    page = "<p>Unser Team: über 1&nbsp;200 Mitarbeiter</p><p>x</p>"
    assert extract_employees(parse_page(page).text)[0] == 1200
    assert extract_employees(parse_page(page.replace("&nbsp;", "&#8239;")).text)[0] == 1200


@pytest.mark.parametrize("text", [
    "Seit 1998 500 Mitarbeiter", "Telefon 0911 123 500 Mitarbeiter", "Halle 3 500 Mitarbeiter", "Musterstraße 12 500 Mitarbeiter",
    "Standorte 12 500 Mitarbeiter", "PLZ 90402 500 Mitarbeiter", "Quote 1,5 500 Mitarbeiter", "Stand 12. 500 Mitarbeiter",
    "Team 25\n500 Mitarbeiter", "Stand März 12 500 Mitarbeiter",
])
def test_neighbouring_numbers_are_not_joined(text):
    assert extract_employees(text)[0] == 500


@pytest.mark.parametrize("text,count", [("1.500 Mitarbeiter", 1500), ("1,500 employees", 1500), ("850 Mitarbeiter", 850), ("rund 90 Mitarbeiter", 90)])
def test_other_notations_are_unchanged(text, count):
    assert extract_employees(text)[0] == count


def _store_count(client, cid, value, snippet):
    with client.app.state.session_factory() as s:
        add_evidence_row(
            s, cid, field_name="employees:unspecified", source_url="https://werk.example/", excerpt=f'Website text: "{snippet}"',
            value_text=str(value), verification=VerificationStatus.ESTIMATED, extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.LOW)
        c = s.get(Company, cid)
        c.company_wide_employee_count = value
        c.employee_info = f"{value} employees (company-wide (geography not stated); stated on the company website)"
        s.commit()


def _counts(client, cid):
    with client.app.state.session_factory() as s:
        c = s.get(Company, cid)
        ev = s.scalar(select(ResearchEvidence).where(ResearchEvidence.company_id == cid, ResearchEvidence.field_name.like("%employees%")))
        return ev.value_text, c.company_wide_employee_count, c.employee_info.split(" (")[0], ev.excerpt


@pytest.mark.parametrize("snippet,stored,expected", [
    ("Wir sind rund 1 500 Mitarbeiter in vielen Teams", 500, 1500),
    ("Halle 3 500 Mitarbeiter in vielen Teams", 500, 500),
    ("Wir sind rund 500 Mitarbeiter in vielen Teams", 500, 500),
])
def test_maintenance_rechecks_stored_excerpts(client, snippet, stored, expected):
    cid, _ = discover(client)
    _store_count(client, cid, stored, snippet)
    with client.app.state.session_factory() as s:
        rows = s.scalar(select(func.count(ResearchEvidence.id)))
        first = maintenance.run(s)
        assert first["website_counts"]["misread_corrected"] == int(stored != expected)
        assert maintenance.run(s)["changes"] == []
        assert s.scalar(select(func.count(ResearchEvidence.id))) == rows
    assert _counts(client, cid) == (str(expected), expected, f"{expected} employees", f'Website text: "{snippet}"')


# ------------------------------------------------------------ companies mapped as buildings
OFFICE = {"building": "office"}


@pytest.mark.parametrize("name,tags", [
    ("Torhaus Nord", {"operator": "Muster Logistik GmbH"}),
    ("Torhaus Nord", {"long_name": "Muster Zentrale AG & Co. KG"}),
    ("Torhaus Nord", {"phone": "+49 911 1"}),
    ("Torhaus Nord", {"contact:email": "info@muster.example"}),
    ("Muster Kompressoren", {}),
    ("MUSTER-Zentrale", {}),
])
def test_a_building_with_company_evidence_goes_to_review(cfg, name, tags):
    c = classify(raw(name, lat=49.45, lon=11.07, tags={**OFFICE, **tags}), cfg)
    assert not c.excluded and c.industry == "unknown" and "company evidence: " in c.reason


@pytest.mark.parametrize("name,tags", [
    ("Haus 12", {}), ("Musterhof", {}), ("Musterratszentrale", {}),("Muster Forum", {"wikidata": "Q1"}),
    ("Torhaus Nord", {"operator": "Stadt Musterstadt"}),
    ("Torhaus Nord", {"operator": "Muster gemeinnützige GmbH"}),
    ("Musterwache", {"emergency": "ambulance_station", "operator": "Muster Rettung GmbH"}),
    ("Ärztezentrum", {"healthcare": "centre", "phone": "+49 911 1"}),
])
def test_a_building_without_company_evidence_stays_excluded(cfg, name, tags):
    assert excluded_category(cfg, name, tags={**OFFICE, **tags}) == "place_or_building"


# ------------------------------------------------------------ the restore note
def _reason(client, cid):
    with client.app.state.session_factory() as s:
        return s.get(Company, cid).status_reason


def _restored(client, note):
    cid, _ = discover(client, name="Musterhaus", tags=OFFICE, website=None)
    assert state(client, cid)[0] == "excluded"
    assert client.post(f"/api/v1/discovery/companies/{cid}/restore", json={"note": note}).status_code == 200
    return cid


@pytest.mark.parametrize("note,lead", [
    ("", "Restored manually. "), ("called them. Real office.", "Restored manually: called them. Real office. ")])
def test_the_restore_note_survives_maintenance_and_new_evidence(client, note, lead):
    cid = _restored(client, note)
    before = _reason(client, cid)
    assert before.startswith(lead)
    with client.app.state.session_factory() as s:
        assert maintenance.run(s)["changes"] == []
    assert _reason(client, cid) == before
    add(client, cid, "employees:unspecified", 400, site=False)
    after = _reason(client, cid)
    assert after != before and after.startswith(lead) and after.count("Restored manually") == 1


def test_a_lost_note_is_put_back_and_other_companies_get_none(client):
    cid = _restored(client, "")
    with client.app.state.session_factory() as s:
        s.get(Company, cid).status_reason = "Candidate: something older"
        s.commit()
        maintenance.run(s)
    assert _reason(client, cid).startswith("Restored manually. ") and "something older" not in _reason(client, cid)


def test_a_company_that_was_not_restored_has_no_restore_note(client):
    cid, _ = discover(client)
    with client.app.state.session_factory() as s:
        maintenance.run(s)
    assert "Restored" not in _reason(client, cid)
