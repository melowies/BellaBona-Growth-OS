"""Company details: readable labels for every stored code, evidence without raw addresses, and visible states."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.employees import SCOPES, field_name
from app.discovery.service import LOCATION_LABELS, SOURCE_LABELS
from app.modules.qualification.service import REASON_LABELS
from app.web import evidence as ev

APP = Path(__file__).resolve().parent.parent / "app"


def stored_field_names() -> set[str]:
    """Every field name the code can store: literals in the source, plus the names built from a source or a scope."""
    literal = re.compile(r"field_name\s*=\s*\"([a-z_:]+)\"|\"(rejected_[a-z_]+)\"")
    names = {a or b for path in APP.rglob("*.py") for a, b in literal.findall(path.read_text(encoding="utf-8"))}
    names |= {field_name(scope) for scope in SCOPES}
    sources = set(SOURCE_LABELS) - {"website"}
    names |= {f"discovery:{s}" for s in sources} | {f"verdict:{s}" for s in SOURCE_LABELS}
    return names


def test_every_stored_field_name_has_its_own_label():
    names = stored_field_names()
    assert {"address", "coordinates", "website_check", "rejected_employees", "employees:location", "verdict:website"} <= names
    unlabelled = {n for n in names if n.removeprefix("rejected_") not in ev.FIELD_LABELS}
    assert not unlabelled
    assert not [n for n in names if re.search(r"[_:]", ev.field_label(n))]


def test_every_method_state_and_reason_has_a_label():
    assert set(ev.METHOD_LABELS) == {m.value for m in ExtractionMethod}
    assert set(ev.STATES) == {s.value for s in VerificationStatus} | {"withdrawn"}
    assert len({icon for _, icon, _ in ev.STATES.values()}) == len(ev.STATES)  # never told apart by colour alone
    assert set(ev.LOCATION_STATES) <= set(LOCATION_LABELS)
    assert not [label for label in REASON_LABELS.values() if "_" in label]


def test_unknown_codes_fall_back_to_words():
    assert ev.field_label("parking_spaces") == "Parking spaces"
    assert ev.signal_label("new_office:opened") == "New office opened"
    assert ev.method_label("carrier_pigeon") == "Carrier pigeon"


@pytest.mark.parametrize("stored, shown", [
    ("overpass lists website https://www.example.test/a_b?x=1", "OpenStreetMap lists website example.test"),
    ("OpenStreetMap way/1: name 'X', man_made=wastewater_plant", "OpenStreetMap way/1: name 'X', man made: wastewater plant"),
    ('Website text: "wir sind 120 Mitarbeiter" [Not used: the number is a year]', 'Website text: "wir sind 120 Mitarbeiter"'),
    ("About 80 people [Method: published_listing]", "About 80 people"),
    ('Website text: "a_b=c"', 'Website text: "a_b=c"'),  # a quotation is never rewritten
    ("", ""),
    (None, ""),
])
def test_readable_text(stored, shown):
    assert ev.readable(stored) == shown


def test_full_text_keeps_the_complete_address():
    url = "https://www.example.test/a_b?x_y=1"
    assert ev.readable(f"wikidata lists website {url}", full_urls=True) == f"Wikidata lists website {url}"


def test_source_names():
    assert ev.source_name("https://www.openstreetmap.org/way/1") == "OpenStreetMap"
    assert ev.source_name("https://www.wikidata.org/wiki/Q1") == "Wikidata"
    assert ev.source_name("http://www.example.test/imprint") == "example.test"
    assert ev.source_name("internal note") == "internal note"


def add(client, company_id: int, **fields):
    body = {"source_url": "https://example.test/deep/page?id=7", "excerpt": "Fictional excerpt", **fields}
    response = client.post(f"/api/v1/companies/{company_id}/evidence", json=body)
    assert response.status_code == 201, response.text


@pytest.fixture
def company_id(client) -> int:
    campaign_id = client.get("/api/v1/campaigns").json()[0]["id"]
    return client.post("/api/v1/companies", json={
        "campaign_id": campaign_id, "name": "Testfirma GmbH", "industry": "industrial", "city": "Nuremberg",
        "website": "https://www.example.test/start?lang=de"}).json()["id"]


def visible(html: str) -> str:
    """What the closed page shows: no expanded parts, tooltips or link targets."""
    main = html[html.index("<main"):html.index("</main>")]
    main = re.sub(r"</summary>.*?</details>", "", main, flags=re.DOTALL)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", main))


def test_page_shows_labels_and_short_sources_and_keeps_everything_reachable(client, company_id):
    long = "Website text: " + "wort " * 60 + "ende"
    add(client, company_id, field_name="discovery:overpass", value_text="Testfirma", extraction_method="directory_public",
        verification_status="inferred", confidence_level="medium", excerpt="overpass lists website https://www.example.test/x")
    add(client, company_id, field_name="rejected_employees", value_text="88000", extraction_method="website_imprint",
        verification_status="estimated", confidence_level="low", excerpt="Fictional group text [Not used: it describes a parent group]")
    add(client, company_id, field_name="verdict:website", value_text="excluded:place_or_building", excerpt=long)

    html = client.get(f"/companies/{company_id}").text
    text = visible(html)
    for code in ("discovery:", "verdict:", "rejected_", "overpass", "directory_public", "directory public", "website_imprint", "place_or_building",
                 "http://", "https://", "[Not used"):
        assert code not in text, code
    for label in ("Listed in OpenStreetMap", "Public directory", "Inferred", "Medium confidence", "Withdrawn", "88,000",
                  "Not a target: place or building", "example.test"):
        assert label in text, label
    # The expanded view holds the whole text, the reason, the complete address and the date.
    assert long in html and "it describes a parent group" in html and "Retrieved" in html
    assert 'title="https://example.test/deep/page?id=7"' in html
    assert ">https://example.test/deep/page?id=7</a>" in html


def test_drawers_name_the_state_and_hide_raw_addresses(client, company_id):
    add(client, company_id, field_name="rejected_legal_name", value_text="Other GmbH", verification_status="verified",
        excerpt="Imprint names the legal entity 'Other GmbH'")
    for url in (f"/companies/{company_id}/drawer", f"/discovery/companies/{company_id}/drawer"):
        html = client.get(url).text
        assert "Not known" in html and "rejected" not in html, url
        assert not re.search(r">\s*https?://", html), url
    assert "Withdrawn" in html


def test_unsafe_source_address_never_becomes_a_link(client, company_id):
    from app.db.models import ResearchEvidence

    with client.app.state.session_factory() as session:
        session.add(ResearchEvidence(company_id=company_id, field_name="industry", source_url="javascript:alert(1)",
                                     excerpt="<b>x</b>", value_text="https://", fingerprint="f" * 64))
        session.commit()
    response = client.get(f"/companies/{company_id}")
    assert response.status_code == 200
    assert 'href="javascript:' not in response.text and "<b>x</b>" not in response.text


def test_people_and_signals_use_labels(client, company_id):
    from app.db.models import BuyingSignal, DecisionMaker

    with client.app.state.session_factory() as session:
        session.add(DecisionMaker(company_id=company_id, full_name="Fictional Person", dedupe_key="fictional", relevance="executive_not_verified_buyer"))
        session.add(BuyingSignal(company_id=company_id, signal_type="hiring_food_role", title="Fictional title", strength=4,
                                 fingerprint="s" * 64))
        session.commit()
    text = visible(client.get(f"/companies/{company_id}").text)
    for label in ("Executive, not verified as a buyer", "Role not known", "Hiring for a food role", "4 of 5", "Unverified"):
        assert label in text, label
    assert "hiring_food_role" not in text and "executive_not" not in text
