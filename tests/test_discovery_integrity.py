"""Phase 3.5: data integrity, relevance, industry, employee scope, location confidence, duplicates, invariants."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.config_loader import config_for_settings
from app.db.models import Company
from app.db.models.company import CompanyLocation
from app.db.models.discovery import DiscoveryRunCompany
from app.discovery.classify import classify
from app.discovery.employees import classify_scope, field_name, scope_of_field
from app.discovery.matching import NameIndex
from app.discovery.pipeline import Criteria, Deduper, Prepared, prepare
from app.discovery.stats import campaign_stats, run_stats
from test_discovery import CENTER, FakeProvider, cfg, companies, finish, install, prep, raw, start  # noqa: F401


# ------------------------------------------------------------ relevance filtering
def excluded_category(cfg, name, **kw):
    c = classify(raw(name, lat=49.45, lon=11.07, **kw), cfg)
    return c.exclusion_category if c.excluded else None


@pytest.mark.parametrize(
    "name,tags,category",
    [
        ("Stadtbibliothek Nürnberg", {"amenity": "library"}, "library"),
        ("Germanisches Nationalmuseum", {"tourism": "museum"}, "museum"),
        ("Cinecittà Kino", {"amenity": "cinema"}, "entertainment"),
        ("Gasthaus Zum Löwen", {"amenity": "restaurant"}, "restaurant_cafe_bar"),
        ("Pfarrkirche St. Lorenz", {"amenity": "place_of_worship"}, "religious"),
    ],
)
def test_venues_are_excluded_with_a_human_readable_reason(cfg, name, tags, category):
    c = classify(raw(name, lat=49.45, lon=11.07, tags=tags), cfg)
    assert c.excluded and c.exclusion_category == category
    assert c.exclusion_reason and len(c.exclusion_reason) > 15
    assert c.persist_when_excluded  # kept for review and manual restoration


def test_corporate_headquarters_of_a_restaurant_chain_is_not_excluded(cfg):
    c = classify(raw("Ostaria Gastronomie GmbH", lat=49.45, lon=11.07, tags={"office": "company"}, website="https://ostaria.example"), cfg)
    assert not c.excluded


def test_wikidata_style_company_with_venue_word_keeps_corporate_status(cfg):
    c = classify(raw("Hotelgruppe Frankenhof AG", lat=49.45, lon=11.07, source="wikidata", tags={}, website="https://f.example"), cfg)
    assert not c.excluded


# ------------------------------------------------------------ industry classification
def industry(cfg, name, **kw):
    return classify(raw(name, lat=49.45, lon=11.07, tags=kw.pop("tags", {"office": "company"}), **kw), cfg)


def test_brewery_is_not_media(cfg):
    assert industry(cfg, "Brauerei Hofmann GmbH").industry != "media"


def test_keywords_use_word_boundaries():
    assert NameIndex("Mediengruppe Nord").matches("medi*")
    assert not NameIndex("Verlagerung GmbH").matches("verlag")
    assert not NameIndex("Kirche St. Lorenz").matches("ki")
    assert NameIndex("Ki Labor GmbH").matches("ki")


def test_ambiguous_names_stay_unknown_with_a_reason(cfg):
    c = industry(cfg, "Müller Beteiligungen GmbH")
    assert c.industry == "unknown" and c.reason


def test_clear_software_company_is_classified_with_confidence(cfg):
    c = industry(cfg, "Datenwerk Software GmbH", tags={"office": "it"})
    assert c.industry in {"it_services", "technology"} and c.confidence in {"medium", "high"}


# ------------------------------------------------------------ employee scope
@pytest.mark.parametrize(
    "text,scope",
    [
        ("Mit rund 2.300 Mitarbeitern in Deutschland, Spanien, China, Frankreich und den USA", "global"),
        ("more than 5,000 colleagues around the world", "global"),
        ("Wir sind rund 80 Mitarbeiter", "unspecified"),
        ("Am Standort Nürnberg arbeiten 120 Mitarbeiter", "location"),
    ],
)
def test_employee_scope_classification(text, scope):
    assert classify_scope(text) == scope


def test_scope_field_roundtrip():
    assert scope_of_field(field_name("global")) == "global"
    assert scope_of_field("employees") == "unspecified"  # legacy plain field


def run_with(client, candidates, **start_kw):
    install(client, {"fake": FakeProvider("fake", candidates)})
    return finish(client, start(client, **start_kw)["id"])


def one(client, run):
    with client.app.state.session_factory() as s:
        return s.scalar(select(Company).where(Company.first_run_id == run["id"]))


def test_worldwide_headcount_never_makes_a_green_icp_match(client):
    big = raw("Weltweit Software GmbH", lat=49.45, lon=11.07, employees=5000, employees_scope="global",
              website="https://w.example", street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    run = run_with(client, [big])
    company = one(client, run)
    assert company.discovery_status != "icp_match"
    assert "does not confirm the on-site headcount" in (company.status_reason or "")


def test_location_headcount_with_confirmed_site_and_second_source_is_icp_match(client):
    a = raw("Standort Software GmbH", lat=49.45, lon=11.07, employees=120, employees_scope="location",
            website="https://s.example", street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    b = raw("Standort Software GmbH", source="fake2", lat=49.4501, lon=11.0701, website="https://s.example",
            street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    install(client, {"fake": FakeProvider("fake", [a]), "fake2": FakeProvider("fake2", [b])})
    run = finish(client, start(client)["id"])
    assert one(client, run).discovery_status == "icp_match"


# ------------------------------------------------------------ location confidence
def test_coordinates_without_street_are_labelled_unverified(client):
    c = raw("Nur Koordinaten Software GmbH", lat=49.45, lon=11.07, website="https://k.example", tags={"office": "it"})
    run = run_with(client, [c])
    with client.app.state.session_factory() as s:
        loc = s.scalar(select(CompanyLocation))
        assert loc.location_confidence == "coordinates_only"
    rows = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/companies").json()["items"]
    assert "address unverified" in rows[0]["location_label"]


def test_wikidata_place_centroid_is_approximate_and_not_headquarters(client):
    c = raw("Zentral Software GmbH", source="wikidata", lat=49.4539, lon=11.0775, coord_precision="place",
            website="https://z.example", tags={}, extra={"headquarters": False})
    run = run_with(client, [c])
    with client.app.state.session_factory() as s:
        loc = s.scalar(select(CompanyLocation))
        assert loc.location_confidence == "approximate" and not loc.is_headquarters


# ------------------------------------------------------------ duplicates
def dup(cfg, items):
    d = Deduper(cfg)
    return [d.add(prep(cfg, i)) for i in items]


def test_legal_suffix_variants_merge(cfg):
    a = raw("Alpha Software GmbH", lat=49.45, lon=11.07, city="Nürnberg", tags={"office": "it"})
    b = raw("Alpha Software", lat=49.4501, lon=11.0701, city="Nürnberg", tags={"office": "it"}, source="x", source_id="2")
    (g1, _, _), (g2, is_dup, _) = dup(cfg, [a, b])
    assert g1 is g2 and is_dup


def test_parent_and_subsidiary_stay_separate(cfg):
    a = raw("Siemens", lat=49.45, lon=11.07, website="https://siemens.example", tags={"office": "it"})
    b = raw("Siemens Healthineers", lat=49.4501, lon=11.0701, website="https://siemens.example", tags={"office": "it"}, source_id="2")
    (g1, _, _), (g2, _, _) = dup(cfg, [a, b])
    assert g1 is not g2


def test_same_name_different_city_stays_separate(cfg):
    a = raw("Beta Software GmbH", lat=49.45, lon=11.07, city="Nürnberg", tags={"office": "it"})
    b = raw("Beta Software GmbH", lat=49.60, lon=11.30, city="Lauf", tags={"office": "it"}, source_id="2")
    (g1, _, _), (g2, _, _) = dup(cfg, [a, b])
    assert g1 is not g2


def test_shared_address_with_unrelated_names_does_not_merge(cfg):
    kw = dict(lat=49.45, lon=11.07, street="Hauptstr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    (g1, _, _), (g2, _, _) = dup(cfg, [raw("Gamma Consulting GmbH", **kw), raw("Delta Logistik GmbH", source_id="2", **kw)])
    assert g1 is not g2


# ------------------------------------------------------------ invariants and statistics
def test_record_funnel_and_ledger_identities(client):
    items = companies(6) + companies(2, prefix="Firma")  # the second batch duplicates the first two
    far = raw("Weit Weg Software GmbH", lat=53.55, lon=9.99, tags={"office": "it"})  # outside the radius
    run = run_with(client, items + [far])
    c = run["counters"]
    assert c["raw"] == c["out_of_radius"] + c["dropped_invalid"] + c["discarded"] + c["duplicates"] + c["groups"]
    assert c["groups"] == c["inserted"] + c["updated"] + c["revisits"] + c["deferred"]
    stats = client.get(f"/api/v1/discovery/runs/{run['id']}/stats").json()
    assert all(ch["ok"] for ch in stats["checks"]), stats["checks"]
    cs = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/stats").json()
    assert all(ch["ok"] for ch in cs["checks"]), cs["checks"]
    assert cs["records"]["active"] + cs["records"]["excluded"] == cs["records"]["companies_total"]


def test_campaign_total_equals_sum_of_inserted_across_runs(client):
    install(client, {"fake": FakeProvider("fake", companies(4))})
    first = finish(client, start(client)["id"])
    finish(client, client.post(f"/api/v1/discovery/runs/{first['id']}/rerun").json()["id"])
    with client.app.state.session_factory() as s:
        inserted = s.scalar(select(func.count(DiscoveryRunCompany.id)).where(DiscoveryRunCompany.outcome == "inserted"))
        assert inserted == s.scalar(select(func.count(Company.id)))


def test_dashboard_counts_only_active_companies(client):
    small = raw("Winzig Software GmbH", lat=49.45, lon=11.07, employees=3, employees_scope="location", website="https://w.example",
                street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    run = run_with(client, companies(3) + [small])
    cs = client.get(f"/api/v1/discovery/campaigns/{run['campaign_id']}/stats").json()
    assert cs["records"]["excluded"] == 1 and cs["records"]["active"] == 3
    from app.modules.dashboard.service import build_summary

    with client.app.state.session_factory() as s:
        assert build_summary(s, run["campaign_id"])["companies"]["total"] == 3


def test_excluded_companies_can_be_restored_and_stay_restored(client):
    small = raw("Winzig Software GmbH", lat=49.45, lon=11.07, employees=3, employees_scope="location", website="https://w.example",
                street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg", tags={"office": "it"})
    run = run_with(client, [small])
    cid = one(client, run).id
    r = client.post(f"/api/v1/discovery/companies/{cid}/restore", json={"note": "checked by hand"})
    assert r.status_code == 200 and r.json()["status"] != "excluded"
    second = finish(client, client.post(f"/api/v1/discovery/runs/{run['id']}/rerun").json()["id"])
    with client.app.state.session_factory() as s:
        assert s.get(Company, cid).discovery_status != "excluded" and second["status"].startswith("completed")


def test_manual_industry_override_keeps_the_original(client):
    run = run_with(client, companies(1))
    cid = one(client, run).id
    r = client.post(f"/api/v1/discovery/companies/{cid}/industry", json={"industry": "pharma", "note": "per website"})
    assert r.status_code == 200 and r.json()["industry"] == "pharma" and r.json()["industry_manual"]
    assert r.json()["industry_original"]
    # A re-run never overwrites the manual value.
    finish(client, client.post(f"/api/v1/discovery/runs/{run['id']}/rerun").json()["id"])
    with client.app.state.session_factory() as s:
        assert s.get(Company, cid).industry == "pharma"
    back = client.delete(f"/api/v1/discovery/companies/{cid}/industry").json()
    assert back["industry"] == r.json()["industry_original"] and not back["industry_manual"]


def test_partial_provider_is_not_reported_as_complete(client):
    class Partial(FakeProvider):
        def discover(self, ctx):
            res = super().discover(ctx)
            res.partial = True
            res.notes = ["headquarters: skipped, request limit reached"]
            return res

    install(client, {"fake": Partial("fake", companies(3))})
    run = finish(client, start(client)["id"])
    assert run["providers"]["fake"]["status"] == "partial"
    assert run["sources_exhausted"] is False and run["status"] == "completed_with_errors"


def test_save_limit_defers_instead_of_dropping_and_continue_processes_them(client):
    install(client, {"fake": FakeProvider("fake", companies(6))})
    manager = client.app.state.discovery
    manager.cfg.providers["fake"].bulk = True
    manager.cfg.defaults.max_saved_per_run = 3
    run = finish(client, start(client)["id"])
    assert run["counters"]["inserted"] == 3 and run["counters"]["deferred"] == 3
    assert run["sources_exhausted"] is False
    r = client.post(f"/api/v1/discovery/runs/{run['id']}/retry-failed?include_deferred=true")
    assert r.status_code == 200
    again = finish(client, run["id"])
    assert again["counters"]["inserted"] == 6 and again["counters"]["deferred"] == 0
    assert again["counters"]["raw"] == 6  # the re-executed provider is not counted twice


# ------------------------------------------------------------ order independence
def test_partial_rerun_does_not_overwrite_other_sources_verdicts(client):
    kw = dict(lat=49.45, lon=11.07, website="https://o.example", street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg")
    osm = raw("Ordnung Werke GmbH", source="overpass", tags={"man_made": "works"}, **kw)
    wd = raw("Ordnung Werke GmbH", source="wikidata", categories=["pharmaceutical industry"], tags={}, **kw)
    a, b = FakeProvider("overpass", [osm]), FakeProvider("wikidata", [wd])
    install(client, {"overpass": a, "wikidata": b})
    run = finish(client, start(client)["id"])
    before = one(client, run)
    b._candidates = []  # the second source contributes nothing this time
    finish(client, client.post(f"/api/v1/discovery/runs/{run['id']}/rerun").json()["id"])
    with client.app.state.session_factory() as s:
        after = s.get(Company, before.id)
        assert (after.industry, after.industry_confidence, after.discovery_status) == (
            before.industry, before.industry_confidence, before.discovery_status)


def test_conflicting_industry_evidence_goes_to_review_not_exclusion(client):
    kw = dict(lat=49.45, lon=11.07, website="https://g.example", street="Teststr.", housenumber="1", postcode="90402", city="Nürnberg")
    osm = raw("Gabel Werke GmbH", source="overpass", tags={"man_made": "works"}, **kw)
    wd = raw("Gabel Werke GmbH", source="wikidata", categories=["logistics"], tags={}, **kw)
    install(client, {"overpass": FakeProvider("overpass", [osm]), "wikidata": FakeProvider("wikidata", [wd])})
    company = one(client, finish(client, start(client)["id"]))
    assert company.discovery_status == "needs_review" and "conflict" in company.status_reason


# ------------------------------------------------------------ defects found by the data audit
def test_ranking_text_is_not_an_employee_count():
    from app.discovery.website import extract_employees

    assert extract_employees("untersucht dafür die 20.000 mitarbeiterstärksten Unternehmen des Landes") is None
    assert extract_employees("Mit rund 2.400 Mitarbeiterinnen und Mitarbeitern in Franken")[0] == 2400
    assert extract_employees("Wir sind rund 80 Mitarbeiter.")[0] == 80
    assert extract_employees("rund 5.000 Mitarbeitern in 8 Firmen")[0] == 5000


@pytest.mark.parametrize("name,site,category", [
    ("Wertstoffhof Ost", "https://www.nuernberg.de/x", "public_body"),
    ("Backhaus Rother Straße", "https://geoportal.bayern.de/y", "monument"),
    ("Metropolis", "https://www.cinecitta.de", "entertainment"),
])
def test_owner_website_identifies_excluded_organisations(cfg, name, site, category):
    assert excluded_category(cfg, name, website=site, tags={"man_made": "works"}) == category


def test_number_only_names_are_excluded_but_short_brands_are_not(cfg):
    assert excluded_category(cfg, "1704", tags={"building": "industrial"}) == "insufficient_identity"
    assert excluded_category(cfg, "O2", tags={"office": "telecommunication"}) is None


def test_small_practice_needs_evidence_a_missing_website_is_not_enough(cfg):
    kw = dict(tags={"office": "advertising_agency"})
    assert excluded_category(cfg, "act3", website="https://a.example", **kw) is None
    assert excluded_category(cfg, "act3", **kw) is None
    assert excluded_category(cfg, "Generalvertretung Muster", tags={"office": "insurance"}) == "small_practice"
    assert excluded_category(cfg, "Notariat am Markt", tags={"office": "notary"}) == "small_practice"


def test_wikidata_venue_without_company_evidence_is_excluded(cfg):
    assert excluded_category(cfg, "City Hostel Nord", source="wikidata") == "hotel"


def test_spacing_variants_on_one_domain_merge(cfg):
    kw = dict(lat=49.45, lon=11.07, city="Nürnberg", website="https://h.example", tags={"office": "energy_supplier"})
    (g1, _, _), (g2, is_dup, _) = dup(cfg, [raw("Herzo Werke", **kw), raw("HerzoWerke", source_id="2", **kw)])
    assert g1 is g2 and is_dup


@pytest.mark.parametrize("name,category", [
    ("Backhaus Höflas 21 (D-5-74-138-215#1)", "monument"),
    ("Bauernhaus in Winkelhaid", "monument"),
    ("Gemeindebücherei Feucht", "library"),
    ("Städtische Berufsschule 8", "education"),
])
def test_register_buildings_and_institutions_from_wikidata_are_excluded(cfg, name, category):
    assert excluded_category(cfg, name, source="wikidata") == category


@pytest.mark.parametrize("name", ["IT-Schulungen GmbH", "Backhaus Software GmbH", "Diehl Aerospace GmbH"])
def test_similar_company_names_are_not_caught(cfg, name):
    assert excluded_category(cfg, name, source="wikidata") is None


# ------------------------------------------------------------ distance, legal names, dashboard scope
def test_distance_belongs_to_the_displayed_address_not_to_a_city_centre_placeholder(client):
    from app.discovery.service import company_row

    run = run_with(client, [raw("Zwei Punkte GmbH", lat=49.50, lon=11.12, street="Weitweg", housenumber="5",
                                postcode="90411", city="Nürnberg", tags={"office": "company"})])
    with client.app.state.session_factory() as s:
        company = s.scalar(select(Company).where(Company.first_run_id == run["id"]))
        site = company.locations[0]
        s.add(CompanyLocation(company_id=company.id, label="Centre", latitude=CENTER[0], longitude=CENTER[1], distance_km=0.2,
                              dedupe_key="coord:centre", location_confidence="approximate"))
        s.flush()
        s.refresh(company, ["locations"])
        row = company_row(company, config_for_settings(client.app.state.settings),[])
        assert site.distance_km > 3 and row["distance_km"] == site.distance_km
        assert row["street"] == "Weitweg 5" and row["latitude"] == site.latitude and not row["distance_approx"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Ergänzungen können jederzeit von der Lebkuchen-Schmidt GmbH & Co. KG", "Lebkuchen-Schmidt GmbH & Co. KG"),
        ("Copyright 2017-2026 TOPCO Retail Logistik GmbH & Co. KG", "TOPCO Retail Logistik GmbH & Co. KG"),
        ("Impressum Dr. Klein Privatkunden AG", "Dr. Klein Privatkunden AG"),
        ("Die ARD.ZDF medienakademie ist eine gemeinnützige GmbH", None),
        ("Verlag der Nürnberger Presse GmbH", "Verlag der Nürnberger Presse GmbH"),
        ("Ingenieurbüro für Bauphysik GmbH & Co. KG", "Ingenieurbüro für Bauphysik GmbH & Co. KG"),
    ],
)
def test_imprint_sentences_are_not_part_of_the_legal_name(text, expected):
    from app.discovery.website import clean_legal_name

    assert clean_legal_name(text) == expected


def test_overview_lists_and_evidence_ignore_excluded_companies_and_internal_verdicts(client):
    from app.db.models import ResearchEvidence
    from app.modules.dashboard.view import build_dashboard

    run = run_with(client, [
        raw("Aktiv Software GmbH", lat=49.45, lon=11.07, tags={"office": "it"}, website="https://aktiv.example"),
        raw("Stadtbibliothek Mitte", lat=49.46, lon=11.08, tags={"amenity": "library"}),
    ])
    with client.app.state.session_factory() as s:
        view = build_dashboard(s, config_for_settings(client.app.state.settings),run["campaign_id"])
        names = {c["name"] for c in view["top_companies"]}
        assert "Aktiv Software GmbH" in names and "Stadtbibliothek Mitte" not in names
        expected = s.scalar(
            select(func.count(ResearchEvidence.id)).join(Company, Company.id == ResearchEvidence.company_id)
            .where(Company.campaign_id == run["campaign_id"], Company.is_simulated.is_(False),
                   Company.discovery_status != "excluded", ~ResearchEvidence.field_name.like("verdict:%")))
        assert view["evidence_quality"]["real_total"] == expected


@pytest.mark.parametrize(
    "text,scope",
    [
        ("HR7 beschäftigt heute im Rahmen der Arbeitnehmerüberlassung über 750 Mitarbeitende, die durch 6 Büros vor Ort betreut werden", "unspecified"),
        ("Heute beschäftigen wir rund 900 Mitarbeiter an fünf Standorten. An unseren Standorten setzen wir auf", "unspecified"),
        ("mit annähernd 400 Mitarbeitern. Diese sind überwiegend am Standort Hamburg beschäftigt", "unspecified"),
        ("Rund 75 Mitarbeiter am Standort Barsbüttel bei Hamburg sind für Sie da", "location"),
        ("Am Standort Hamburg arbeiten über 2.400 Mitarbeiter*innen und Lernende", "location"),
    ],
)
def test_only_a_statement_about_one_site_is_a_location_count(text, scope):
    assert classify_scope(text) == scope


def test_a_count_naming_another_town_is_not_attached_to_this_site():
    from types import SimpleNamespace

    from app.discovery.website import site_for_count

    here = SimpleNamespace(location_confidence="confirmed", city="Hamburg")
    company = SimpleNamespace(locations=[here])
    assert site_for_count(company, "75 Mitarbeiter am Standort Barsbüttel bei Hamburg") is None
    assert site_for_count(company, "120 Mitarbeiter am Standort Hamburg") is here


def test_head_office_address_is_not_shown_as_the_local_site():
    from types import SimpleNamespace

    from app.discovery.service import site_address

    site = SimpleNamespace(latitude=49.45, longitude=11.07, distance_km=0.4, location_confidence="coordinates_only",
                           street=None, postal_code=None, city=None)
    company = SimpleNamespace(locations=[site], street="Isaac-Fulda-Allee 18", postal_code="55124", city="Mainz")
    shown = site_address(company)
    assert shown["street"] is None and shown["city"] is None
    assert shown["other"] == "Isaac-Fulda-Allee 18, 55124 Mainz"


def test_static_assets_are_versioned(client):
    html = client.get("/discovery").text
    assert "/static/js/discover.js?v=" in html and "/static/css/discover.css?v=" in html
    assert "x-init=\"init()\"" not in html  # Alpine calls init() itself; a second call doubles every request
