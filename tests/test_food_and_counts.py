"""Phase 3.6: food companies are industrial or technology only on evidence; verified and estimated site counts stay apart."""

from __future__ import annotations

import csv
import io
import subprocess
import sys

import pytest
from sqlalchemy import select

from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import maintenance
from app.discovery.classify import classify, industry_from_website
from app.discovery.headcount import ESTIMATION_METHODS, estimation_method
from app.discovery.pipeline import add_evidence_row
from app.modules.campaigns.service import get_default_campaign
from app.modules.companies import service as companies
from app.modules.qualification.service import evaluate_company
from test_discovery import cfg, raw  # noqa: F401
from test_discovery_integrity import excluded_category, industry
from test_stage_promotion import SITE, add, discover, state


def wiki(cfg, name, *labels, **kw):
    return classify(raw(name, lat=49.45, lon=11.07, source="wikidata", tags={}, categories=sorted(labels), **kw), cfg)


# ------------------------------------------------------------ production
@pytest.mark.parametrize("tags", [{"industrial": "brewery"}, {"industrial": "bakery", "man_made": "works"}, {"craft": "brewery"}])
def test_a_mapped_production_site_is_industrial(cfg, tags):
    c = industry(cfg, "Muster", tags=tags)
    assert (c.industry, c.confidence) == ("industrial", "medium")


@pytest.mark.parametrize("label", ["Lebensmittelindustrie", "Getränkeindustrie", "Süßwarenindustrie", "Braugewerbe",
                                   "Herstellung von Süßwaren (ohne Dauerbackwaren)", "Herstellung von Zucker"])
def test_a_register_label_for_making_food_is_industrial(cfg, label):
    c = wiki(cfg, "Muster GmbH", label)
    assert (c.industry, c.confidence) == ("industrial", "medium") and "food production" in c.reason


def test_a_production_label_wins_over_a_trade_label_wherever_it_is_listed(cfg):
    assert wiki(cfg, "Muster GmbH", "Lebensmittel- und Landhandel", "Lebensmittelindustrie").industry == "industrial"


@pytest.mark.parametrize("name", ["Muster Brauerei GmbH", "Fleischwarenfabrik Muster GmbH"])
def test_a_producer_name_with_a_legal_form_is_industrial(cfg, name):
    c = industry(cfg, name)
    assert (c.industry, c.confidence) == ("industrial", "medium")


def test_a_producer_name_nobody_else_describes_is_weak(cfg):
    c = wiki(cfg, "Brauerei Muster")
    assert (c.industry, c.confidence, c.excluded) == ("industrial", "low", False)


def test_making_machines_for_the_food_industry_is_not_food_production(cfg):
    c = wiki(cfg, "Muster", "Herstellung von Maschinen für die Nahrungs- und Genussmittelerzeugung")
    assert c.industry == "industrial" and "food" not in c.reason


# ------------------------------------------------------------ trade, sector words, suppliers, food technology
@pytest.mark.parametrize("labels", [["Lebensmitteleinzelhandel"], ["Lebensmittel- und Landhandel"], ["Großhandel mit Fleisch und Fleischwaren", "Lagerei"],
                                    ["Anbau von Pflanzen zur Herstellung von Getränken"], ["Lebensmittelwirtschaft"]])
def test_trade_farming_and_the_bare_sector_need_a_check(cfg, labels):
    c = wiki(cfg, "Muster GmbH", *labels)
    assert (c.industry, c.confidence, c.excluded) == ("food_beverage", "low", False)


@pytest.mark.parametrize("name", ["Muster Lebensmittelhandel GmbH", "Muster Lebensmittel Verwaltungs GmbH"])
def test_a_food_word_in_a_name_is_not_production(cfg, name):
    c = industry(cfg, name)
    assert (c.industry, c.confidence) == ("food_beverage", "low")


def test_an_industrial_area_does_not_turn_a_trader_into_a_producer(cfg):
    tags, name = {"landuse": "industrial"}, "Muster Lebensmittelhandel GmbH"
    assert industry(cfg, name, tags=tags, place_type="industrial_site").industry == "food_beverage"
    assert industry(cfg, name, tags={"man_made": "works"}, place_type="works").industry == "industrial"


def test_a_food_science_chair_is_no_producer(cfg):
    c = industry(cfg, "Lehrstuhl für Lebensmittelchemie", tags={"office": "research"})
    assert (c.industry, c.confidence) == ("technology", "medium")


@pytest.mark.parametrize("text,food_company,expected", [
    ("Muster: Herstellung & Handel von Molkereiprodukten", False, "industrial"),
    ("Muster Bier, älteste Privatbrauerei im Umland", False, "industrial"),
    ("Süßwarengroßhandel in Nürnberg", False, "food_beverage"),
    ("Biologische und regionale Lebensmittel", False, "food_beverage"),
    ("Prozessautomation für Getränke und Nahrungsmittel", False, None),
    ("Additive für die Lebensmittel- & Getränkeindustrie sowie für Energieversorger", False, None),
    ("Anlagenbau für Süßwaren und Lebensmittel", False, "industrial"),
    ("FoodTech aus Hamburg", False, "technology"),
    ("Marine biomanufacturing company", True, "technology"),
    ("Marine biomanufacturing company", False, None),  # could be pharma: nothing says food
])
def test_website_wording_separates_producers_traders_suppliers_and_food_tech(cfg, text, food_company, expected):
    assert industry_from_website(text, cfg, food_company=food_company)[0] == expected


# ------------------------------------------------------------ venues and headquarters
@pytest.mark.parametrize("name,labels", [("Brauereigasthof Muster", []), ("Musters Braukeller", ["Braugewerbe"]), ("Musterhäusle", ["Restaurant"])])
def test_brewery_inns_and_single_restaurants_are_venues(cfg, name, labels):
    assert wiki(cfg, name, *labels).exclusion_category == "restaurant_cafe_bar"


def test_the_company_behind_restaurants_is_kept(cfg):
    assert not wiki(cfg, "Muster Restaurant Holding GmbH", "Lebensmittelwirtschaft").excluded
    assert not wiki(cfg, "Muster Gasthaus Betriebs AG", "Restaurant").excluded
    assert not industry(cfg, "Muster Gastronomie Zentrale GmbH").excluded


def test_a_production_bakery_is_not_a_shop(cfg):
    assert excluded_category(cfg, "Bäckerei Muster", tags={"industrial": "bakery"}) is None
    assert excluded_category(cfg, "Bäckerei Muster", tags={"office": "company"}) == "retail_store"


def test_a_brewery_building_is_a_building(cfg):
    assert wiki(cfg, "Brauerei").exclusion_category == "place_or_building"
    assert wiki(cfg, "Ehem. Brauereigebäude in Musterdorf").exclusion_category == "place_or_building"
    assert not wiki(cfg, "Brauerei", website="https://b.example").excluded


@pytest.mark.parametrize("title,excluded", [
    ("Muster | Hausbrauerei | fränkische Küche | gleich reservieren!", True),
    ("Muster | Hausbrauerei | fränkische Küche", False),
    ("Muster Gruppe: 12 Häuser, fränkische Küche, gleich reservieren", False),
    ("Reservierungssoftware für Ihr Restaurant: Tisch reservieren leicht gemacht", False),
])
def test_a_gmbh_that_runs_one_restaurant_is_a_venue_only_on_two_signs(client, title, excluded):
    cid, _ = discover(client, sources=("fake",), name="Muster Betriebs GmbH", tags={"office": "company"})
    with client.app.state.session_factory() as s:
        add_evidence_row(s, cid, field_name="website_check", source_url="https://werk.example/", value_text="reachable",
                         excerpt=f"Official website answered (page title: {title})", verification=VerificationStatus.VERIFIED,
                         extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.HIGH)
        s.commit()
        maintenance.run(s)
        assert maintenance.run(s)["changes"] == []
    assert (state(client, cid)[0] == "excluded") is excluded


# ------------------------------------------------------------ stored food companies
def food_company(client, name="Muster Food GmbH", *, label="Lebensmittelindustrie", title=None, legal_name=None):
    cid, run = discover(client, name=name, tags={}, categories=[label])
    with client.app.state.session_factory() as s:
        if title:
            add_evidence_row(s, cid, field_name="website_check", source_url="https://werk.example/", value_text="reachable",
                             excerpt=f"Official website answered (page title: {title})", verification=VerificationStatus.VERIFIED,
                             extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.HIGH)
        s.get(Company, cid).legal_name = legal_name
        s.commit()
        maintenance.run(s)
    return cid, run


def company(client, cid):
    with client.app.state.session_factory() as s:
        c = s.get(Company, cid)
        return c.industry, c.industry_confidence, c.status_reason


def test_a_food_manufacturer_matches_only_with_all_four_criteria(client):
    cid, _ = food_company(client)
    assert company(client, cid)[:2] == ("industrial", "medium") and state(client, cid)[0] == "new"
    assert add(client, cid, "employees:location", 120)["icp_gate"] == "matched"


def test_a_food_trader_never_matches_automatically(client):
    cid, _ = food_company(client, label="Lebensmitteleinzelhandel")
    q = add(client, cid, "employees:location", 120)
    assert (q["icp_gate"], q["incomplete"], q["negative"]) == ("needs_verification", ["industry_unconfirmed"], [])
    status, reason = state(client, cid)[0], company(client, cid)[2]
    assert status == "needs_review" and "neither production nor food technology" in reason


def test_food_technology_needs_the_register_and_the_website(client):
    cid, _ = food_company(client, title="Marine biomanufacturing at scale")
    assert company(client, cid)[:2] == ("technology", "medium")
    with client.app.state.session_factory() as s:
        assert maintenance.run(s)["changes"] == []


def test_a_legal_name_that_says_trade_weakens_a_production_label(client):
    cid, _ = food_company(client, legal_name="Muster Trade GmbH")
    assert company(client, cid)[:2] == ("industrial", "low")


def test_a_manual_industry_survives_the_food_rules(client):
    cid, _ = food_company(client)
    client.post(f"/api/v1/discovery/companies/{cid}/industry", json={"industry": "logistics"})
    with client.app.state.session_factory() as s:
        maintenance.run(s)
    assert company(client, cid)[0] == "logistics"


# ------------------------------------------------------------ verified and estimated site headcounts
def estimate(client, cid, value=120, *, source="https://werk.example/about", confidence="low", method="published_statement"):
    site = client.get(f"/api/v1/companies/{cid}").json()["locations"][0]["id"]
    body = {"field_name": "employees:location", "value_text": str(value), "source_url": source, "excerpt": f"{value} am Standort",
            "verification_status": "estimated", "location_id": site, "confidence_level": confidence, "estimation_method": method}
    r = client.post(f"/api/v1/companies/{cid}/evidence", json=body)
    assert r.status_code == 201, r.text
    return client.get(f"/api/v1/companies/{cid}").json()["qualification"]


def surfaces(client, cid, run):
    pages = {u: client.get(u).text for u in (f"/companies/{cid}", f"/companies/{cid}/drawer", f"/discovery/companies/{cid}/drawer")}
    base = f"/api/v1/discovery/campaigns/{run['campaign_id']}"
    row = next(csv.DictReader(io.StringIO(client.get(f"{base}/export.csv").text.lstrip("\ufeff"))))
    return pages, row, client.get(f"{base}/companies").json()["items"][0]


def test_a_supported_estimate_matches_and_is_labelled_estimated_everywhere(client):
    cid, run = discover(client)
    q = estimate(client, cid)
    assert (q["icp_gate"], q["site_headcount_quality"]) == ("matched", "estimated")
    label = "estimated: published statement, low confidence"
    pages, row, item = surfaces(client, cid, run)
    assert all(label in html for html in pages.values())
    assert ESTIMATION_METHODS["published_statement"][1].split("'")[0] in pages[f"/companies/{cid}"]
    assert (row["employees_onsite"], row["employees_onsite_quality"], row["employees_onsite_method"], row["employees_onsite_confidence"]) == (
        "120", "estimated", "published statement", "low")
    assert label in row["site_headcount_statements"] and "https://werk.example/about" in row["site_headcount_statements"]
    assert (item["employees_onsite_quality"], item["employees_onsite_label"]) == ("estimated", label)
    assert label in company(client, cid)[2]


def test_a_verified_count_is_labelled_verified_everywhere(client):
    cid, run = discover(client)
    assert add(client, cid, "employees:location", 120)["site_headcount_quality"] == "verified"
    pages, row, item = surfaces(client, cid, run)
    assert row["employees_onsite_quality"] == item["employees_onsite_quality"] == "verified"
    assert all("estimated:" not in html for html in pages.values()) and "120, verified" in company(client, cid)[2]


@pytest.mark.parametrize("change,missing", [
    ({"source": "phone call"}, "source link and excerpt"), ({"method": None}, "documented method"), ({"confidence": None}, "confidence level")])
def test_an_estimate_lacking_support_is_shown_but_decides_nothing(client, change, missing):
    cid, run = discover(client)
    for value in (120, 12):  # neither a match nor a rejection
        q = estimate(client, cid, value, **change)
        assert (q["icp_gate"], q["incomplete"], q["negative"]) == ("needs_verification", ["site_estimate_unsupported"], [])
    assert state(client, cid)[0] == "needs_review"
    counts = client.get(f"/api/v1/companies/{cid}").json()["qualification"]["site_headcounts"]
    assert {(c["count"], c["quality"], tuple(c["missing"])) for c in counts} == {(120, "incomplete", (missing,)), (12, "incomplete", (missing,))}
    pages, row, _ = surfaces(client, cid, run)
    assert all(f"no {missing}" in html for html in pages.values()) and f"no {missing}" in row["site_headcount_statements"]


def test_support_added_later_completes_the_estimate(client):
    cid, _ = discover(client)
    estimate(client, cid, method=None)
    assert estimate(client, cid)["icp_gate"] == "matched"


def test_a_method_must_be_documented(client):
    cid, _ = discover(client)
    r = client.post(f"/api/v1/companies/{cid}/evidence", json={
        "field_name": "employees:location", "value_text": "90", "source_url": "https://w.example", "excerpt": "x", "estimation_method": "gut_feeling"})
    assert r.status_code == 422
    assert estimation_method("90 [Method: gut_feeling]", ExtractionMethod.WEBSITE_IMPRINT) is None


def test_the_method_of_an_old_row_comes_only_from_what_is_stored():
    assert estimation_method('Website text: "60 am Standort"', ExtractionMethod.WEBSITE_IMPRINT) == "published_statement"
    assert estimation_method("60 am Standort", ExtractionMethod.MANUAL) is None
    assert estimation_method("60 am Standort", ExtractionMethod.AI_EXTRACTION) is None


def test_the_gap_script_lists_companies_missing_only_a_site_headcount(client, tmp_path):
    cid, _ = discover(client)
    with client.app.state.session_factory() as s:
        path = s.get_bind().url.database
        before = s.scalars(select(ResearchEvidence.id)).all()
    run = subprocess.run([sys.executable, "scripts/headcount_gap.py", path], capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    assert "1 companies lack only a site headcount" in run.stdout and SITE["city"] in run.stdout and "Employee count not known" in run.stdout
    estimate(client, cid)
    run = subprocess.run([sys.executable, "scripts/headcount_gap.py", path], capture_output=True, text=True, encoding="utf-8")
    assert "0 companies lack only" in run.stdout and "{'estimated': 1}" in run.stdout
    with client.app.state.session_factory() as s:
        assert len(s.scalars(select(ResearchEvidence.id)).all()) == len(before) + 1


# ------------------------------------------------------------------ companies entered by hand
@pytest.mark.parametrize("row, state_of_count, quality", [
    (None, "incomplete", None),
    ({"verification_status": VerificationStatus.ESTIMATED, "confidence_level": ConfidenceLevel.LOW}, "incomplete", None),
    ({"verification_status": VerificationStatus.ESTIMATED, "confidence_level": ConfidenceLevel.LOW,
      "estimation_method": "published_listing"}, "confirmed", "estimated"),
    ({"verification_status": VerificationStatus.VERIFIED}, "confirmed", "verified"),
])
def test_a_hand_entered_company_needs_a_supported_site_headcount_too(client, row, state_of_count, quality):
    with client.app.state.session_factory() as s:
        campaign = get_default_campaign(s)
        made = companies.create_company(s, campaign_id=campaign.id, name="Hand Entered GmbH", industry="manufacturing", city="Nuremberg")
        site = companies.add_location(s, made.id, label="Plant", city="Nuremberg", location_employee_count=5000)
        if row:
            companies.add_evidence(s, made.id, field_name="employees:location", value_text="5000", location_id=site.id,
                                   source_url="https://hand.example/about", excerpt="5000 people work here", **row)
        result = evaluate_company(s, made, campaign).as_dict()
    assert "headcount" in result[state_of_count] or (state_of_count == "incomplete" and "site_estimate_unsupported" in result["incomplete"])
    assert result["site_headcount_quality"] == quality
    assert result["employee_count"] == (5000 if quality else None)
