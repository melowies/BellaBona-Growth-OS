"""Phase 3.6: relevance and headcount rules. Every rule is shown catching its case and sparing a similar one."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.db.models import Company, ResearchEvidence
from app.db.models.discovery import HttpCacheEntry
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import maintenance, reclassify
from app.discovery.classify import classify, industry_from_website, venue_from_website
from app.discovery.employees import count_rejection
from app.discovery.matching import NameIndex
from app.discovery.pipeline import add_evidence_row
from app.discovery.website import extract_employees
from test_discovery import FakeProvider, cfg, finish, install, raw, start  # noqa: F401
from test_discovery_integrity import excluded_category, industry


# ------------------------------------------------------------ missing information is incomplete, not negative
def test_a_bare_company_record_is_incomplete_not_excluded(cfg):
    c = classify(raw("ABC:XY", lat=49.45, lon=11.07, tags={"office": "company"}), cfg)
    assert not c.excluded and c.industry == "unknown" and "identity incomplete" in c.reason


def test_a_mapped_building_without_an_office_is_a_building(cfg):
    assert excluded_category(cfg, "Torhaus Nord", tags={"building": "office"}) == "place_or_building"
    assert excluded_category(cfg, "Torhaus Nord", tags={"building": "office", "office": "company"}) is None
    assert excluded_category(cfg, "Torhaus Nord GmbH", tags={"building": "office"}) is None


def test_the_operator_name_supplies_the_legal_form_only_for_the_same_company(cfg):
    same = classify(raw("Muster", lat=49.45, lon=11.07, tags={"office": "company", "operator": "Muster Franken eG"}), cfg)
    other = classify(raw("Muster", lat=49.45, lon=11.07, tags={"office": "company", "operator": "Andere Betriebs GmbH"}), cfg)
    assert "corporate legal form" in same.signals and "corporate legal form" not in other.signals


# ------------------------------------------------------------ institutions, places, venues, trades
@pytest.mark.parametrize("name", ["Berufsgenossenschaft Holz", "Jobcenter Mitte", "Agentur für Arbeit", "Verwaltungsgemeinschaft Tal"])
def test_statutory_bodies_are_public(cfg, name):
    assert excluded_category(cfg, name, tags={"office": "insurance"}) == "public_body"


def test_a_cooperative_is_not_a_statutory_body(cfg):
    assert excluded_category(cfg, "Baugenossenschaft Mitte eG", tags={"office": "company"}) is None


@pytest.mark.parametrize("name", ["Beispielsberg", "Musterhof", "Obere Mustermühle (Musterdorf)", "Musterstraße 23"])
def test_a_bare_register_item_named_like_a_place_is_a_place(cfg, name):
    found = excluded_category(cfg, name, source="wikidata", coord_precision="item")
    assert found == ("place_or_building" if name != "Obere Mustermühle (Musterdorf)" else None)  # two words: not certain


@pytest.mark.parametrize("facts", [
    {"website": "https://m.example"}, {"employees": 80}, {"categories": ["Maschinenbau"]}, {"coord_precision": "place"},
])
def test_any_company_fact_keeps_a_place_like_name(cfg, facts):
    kw = {"source": "wikidata", "coord_precision": "item", **facts}
    assert excluded_category(cfg, "Beispielsberg", **kw) is None


def test_a_diner_is_a_restaurant_but_similar_words_are_not(cfg):
    assert excluded_category(cfg, "Route 1 Diner", tags={"office": "company"}) == "restaurant_cafe_bar"
    assert excluded_category(cfg, "Dinertech", tags={"office": "company"}) is None


def test_a_foundation_with_a_commercial_legal_form_is_a_company(cfg):
    assert excluded_category(cfg, "Muster Stiftung & Co. KG", tags={"office": "company"}) is None
    assert excluded_category(cfg, "Muster Stiftung", tags={"office": "company"}) == "nonprofit"


def test_craft_tags_name_the_trade(cfg):
    assert industry(cfg, "Muster & Beispiel", tags={"craft": "plumber"}).industry == "real_estate_construction"
    assert industry(cfg, "Muster & Beispiel", tags={"craft": "unlisted"}).industry == "unknown"


# ------------------------------------------------------------ website wording
def test_partner_wording_is_not_the_name_part_and_partner():
    assert not NameIndex("Ihr Partner für Heizung").matches("& partner")
    assert NameIndex("Muster & Partner").matches("& partner") and NameIndex("Muster und Partner").matches("& partner")


@pytest.mark.parametrize("text,expected", [
    ("Kompetente Beratung für Ihr Zuhause", None),
    ("Konzepte für Freizeitparks und Gastronomie", None),
    ("Planungsbüro: Beratung und Planungsleistungen", "professional_services"),  # two different words
    ("Unternehmensberatung in Nürnberg", "professional_services"),
    ("Steuerkanzlei Muster", "professional_services"),
])
def test_one_marketing_word_is_no_industry_evidence(cfg, text, expected):
    assert industry_from_website(text, cfg)[0] == expected


def test_a_website_can_reveal_a_venue(cfg):
    assert venue_from_website("Haarsystem gegen Haarausfall", cfg)[0] == "personal_services"
    assert venue_from_website("Software für Friseure und Hotels", cfg) is None


# ------------------------------------------------------------ whose headcount is it?
OWN = ("Muster Werke", "Muster Werke GmbH", "muster-werke.example")


@pytest.mark.parametrize("before,number,after,word", [
    ("Globale Unternehmen vertrauen uns. Erfolgsgeschichten: Technologiekonzern, ", "36.600", " weltweit", "customer"),
    ("we belong to a community of ", "88,000", " of the Beispiel Group", "Beispiel"),
    ("Lösungen für Unternehmen mit ", "50", "", "size range"),
    ("Gegründet ", "1998", "", "year"),
    ("Im Jahr 1995 hatte das Unternehmen ", "300", "", "historical"),
    ("Eine Tochtergesellschaft mit ", "70", "", "subsidiary"),
])
def test_other_peoples_headcounts_are_rejected_with_the_reason(before, number, after, word):
    assert word in (count_rejection(before, number, after, OWN) or "")


@pytest.mark.parametrize("before,number,after", [
    ("Wir sind ein Team von rund ", "80", ""),
    ("Die Muster Werke GmbH beschäftigt ", "250", " in Nürnberg"),
    ("Kunden vertrauen uns. Wir beschäftigen ", "120", ""),
    ("Seit 1998 wachsen wir: heute ", "400", ""),
    ("", "900", " der Muster Gruppe"),
])
def test_the_companys_own_headcount_is_kept(before, number, after):
    assert count_rejection(before, number, after, OWN) is None


def test_an_organisation_in_another_page_block_does_not_own_the_count():
    text = "Projekt Beispiel Holding\nMenü\nKontakt\nMit 900 Mitarbeitern an vielen Orten"
    assert extract_employees(text, OWN)[0] == 900


# ------------------------------------------------------------ stored evidence reviewed again
def _stored(client):
    """One company whose stored evidence predates the rules: a foreign headcount and a marketing industry."""
    company = raw("Muster Werke", lat=49.45, lon=11.07, website="https://muster-werke.example", tags={"office": "company"})
    venue = raw("Haar Center", lat=49.46, lon=11.08, website="https://haar.example", tags={"office": "company"})
    install(client, {"fake": FakeProvider("fake", [company, venue])})
    run = finish(client, start(client)["id"])
    factory = client.app.state.session_factory
    with factory() as s:
        ids = dict(s.execute(select(Company.name, Company.id).where(Company.first_run_id == run["id"])).all())
        web = dict(verification=VerificationStatus.ESTIMATED, extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.LOW)
        first, second = ids["Muster Werke"], ids["Haar Center"]
        url, page = "https://muster-werke.example/", "Muster Werke: Ihre Beratung"
        text = "Globale Unternehmen vertrauen uns: ein Konzern mit 36.600 Mitarbeitern weltweit"
        s.add(HttpCacheEntry(key="k1", url=url, status_code=200,
                             body=f"<html><head><title>{page}</title></head><body><p>{text}</p></body></html>"))
        for cid, field, value, excerpt in (
            (first, "website_check", "reachable", f"Official website answered (page title: {page})"),
            (first, "industry", "professional_services", f"Website metadata (keyword 'beratung*'): {page}"),
            (first, "employees:global", "36600", f'Website text: "{text}"'),
        ):
            add_evidence_row(s, cid, field_name=field, source_url=url, excerpt=excerpt, value_text=value, **web)
        add_evidence_row(s, second, field_name="website_check", source_url="https://haar.example/", value_text="reachable",
                         excerpt="Official website answered (page title: Haarsystem gegen Haarausfall)", **web)
        s.get(Company, first).company_wide_employee_count = 36600
        s.commit()
    return factory, first, second


def test_review_withdraws_with_reasons_keeps_every_row_and_is_idempotent(client):
    factory, first, second = _stored(client)
    with factory() as s:
        before = s.scalar(select(func.count(ResearchEvidence.id)))
        companies = s.scalar(select(func.count(Company.id)))
        assert maintenance.run(s)["changes"]
        assert s.scalar(select(func.count(ResearchEvidence.id))) >= before
        assert s.scalar(select(func.count(Company.id))) == companies
        rows = {r.field_name: r for r in s.scalars(select(ResearchEvidence).where(ResearchEvidence.company_id == first))}
        assert "customer reference" in rows["rejected_employees"].excerpt and "36.600" in rows["rejected_employees"].excerpt
        assert "[Not used:" in rows["rejected_industry"].excerpt
        company, venue = s.get(Company, first), s.get(Company, second)
        assert company.company_wide_employee_count is None and company.employee_info is None
        assert (company.discovery_status, company.industry) == ("new", "industrial")  # its name says "Werke"
        assert (venue.discovery_status, venue.exclusion_category) == ("excluded", "personal_services")
        again = maintenance.run(s)
        assert again["changes"] == [] and again["website_counts"] == {"withdrawn": 0, "reasons_added": 0, "misread_corrected": 0}
        assert not any(again["website_metadata"].values()) and again["source_verdicts_changed"] == 0


def test_preview_lists_the_changes_and_changes_nothing(client):
    factory, first, _ = _stored(client)
    with factory() as s:
        listed = maintenance.run(s, commit=False)["changes"]
        s.rollback()
    with factory() as s:
        assert s.get(Company, first).company_wide_employee_count == 36600
        assert maintenance.run(s)["changes"] == listed


def test_a_venue_excluded_by_its_website_can_be_restored_and_stays_restored(client):
    factory, _, second = _stored(client)
    with factory() as s:
        maintenance.run(s)
    assert client.post(f"/api/v1/discovery/companies/{second}/restore", json={}).status_code == 200
    with factory() as s:
        maintenance.run(s)
        assert s.get(Company, second).discovery_status != "excluded"


def test_a_wikidata_record_is_rebuilt_from_its_stored_evidence():
    text = "Wikidata Q1: 'Muster AG'; employees 120 (2020-01-01); industry A, B, C; website https://m.example"
    c = reclassify.wikidata_candidate("https://www.wikidata.org/wiki/Q1", "Muster AG", text,
                                      "wikidata places the centre of the headquarters city at 1, 2", "Wikidata industry 'Kabel' (keyword 'kabel*')")
    assert (c.employees, c.website, c.coord_precision) == (120, "https://m.example", "place")
    assert c.categories == ["A", "B", "C", "Kabel"]
