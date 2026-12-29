"""Overview table, grouped evidence, honest notices and one way to show missing information."""

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.web.evidence import EvidenceRow, evidence_groups

WEB = Path(__file__).resolve().parent.parent / "app" / "web"


def _row(id: int, label: str = "Map position", value: str = "49.1, 11.0", state: str = "inferred", source: str = "Wikidata"):
    return EvidenceRow(id=id, label=label, value=value, short="", text="", full="", url="", source=source, method="",
                       state=state, confidence="low", reason=None, estimate=None, retrieved_at=datetime.now(timezone.utc))


def test_groups_keep_every_record_and_its_state():
    rows = [_row(1), _row(2, value="49.2, 11.0"), _row(3, value="49.3, 11.0"), _row(4, value="49.4, 11.0"), _row(5, value="49.5, 11.0"),
            _row(6, state="verified"), _row(7, label="Website")]
    groups = evidence_groups(rows)
    assert [[r.id for r in g.rows] for g in groups] == [[1, 2, 3, 4, 5], [6], [7]]
    assert groups[0].summary == "49.1, 11.0; 49.2, 11.0; 49.3, 11.0 and 2 more"


def test_two_records_are_grouped_only_when_they_agree():
    assert len(evidence_groups([_row(1), _row(2)])) == 1
    assert len(evidence_groups([_row(1), _row(2, value="49.2, 11.0")])) == 2
    assert evidence_groups([_row(1), _row(2)])[0].summary == "All 2 say: 49.1, 11.0"


def test_one_website_written_two_ways_is_one_value():
    site = [_row(1, "Website", "https://www.memmert.com/"), _row(2, "Website", "http://memmert.com")]
    assert [g.summary for g in evidence_groups(site)] == ["All 2 say: memmert.com"]
    assert len(evidence_groups([site[0], _row(3, "Website", "https://memmert.com/jobs")])) == 2


@pytest.fixture
def company_id(client):
    with client.app.state.session_factory() as session:
        company = Company(campaign_id=1, name="Alpha GmbH", dedupe_key="alpha", city="Unknown", country="Germany", industry="unknown", discovery_status="new",
                          verification_status=VerificationStatus.INFERRED, source_url="https://example.test/")
        session.add(company)
        session.flush()
        session.add_all([ResearchEvidence(
            company_id=company.id, fingerprint=f"f{i}", field_name="coordinates", value_text=f"49.{i},11.0", source_url=f"https://example.test/{i}",
            excerpt=f"Position {i}", extraction_method=ExtractionMethod.REGISTER_PUBLIC, confidence_level=ConfidenceLevel.LOW,
            verification_status=VerificationStatus.INFERRED) for i in range(1, 7)])
        session.commit()
        return company.id


@pytest.mark.parametrize("url", ["/companies/{}", "/discovery/companies/{}/drawer"])
def test_every_stored_record_is_on_the_page(client, company_id, url):
    html = client.get(url.format(company_id)).text
    with client.app.state.session_factory() as session:
        stored = {str(e.id) for e in session.query(ResearchEvidence).filter_by(company_id=company_id)}
    assert sorted(re.findall(r'data-evidence="(\d+)"', html)) == sorted(stored)
    assert all(f"Position {i}" in html and f"https://example.test/{i}" in html for i in range(1, 7))
    assert html.count("ev-group-btn") == 1 and "6 records" in html and "and 3 more" in html


def test_overview_uses_the_company_table(client, company_id):
    html = client.get("/").text
    table = html[html.index("top-table"):html.index("</table>", html.index("top-table"))]
    assert "co-avatar" in table and "Single source" in table and "state-inferred" in table
    assert "Industry not known" in table and "Unknown" not in table
    assert table.count('class="missing"') == 2 and "Not scored" in table  # town and headcount are a dash
    assert "min-width: 1040px" not in (WEB / "static/css/app.css").read_text(encoding="utf-8")


def test_missing_information_has_one_look_everywhere():
    templates = {p.name: p.read_text(encoding="utf-8") for p in (WEB / "templates").rglob("*.html")}
    assert not [n for n, text in templates.items() if 'class="unknown"' in text]
    assert not [n for n, text in templates.items() if re.search(r">(Unknown|[A-Z][a-z ]+ unknown)<", text)]


def test_a_run_that_did_not_finish_is_never_green():
    js = (WEB / "static/js/discover.js").read_text(encoding="utf-8")
    outcome = js[js.index("outcome: function"):js.index("completeness: function")]
    success = outcome.index('type: "success"')
    assert outcome.count('type: "success"') == 1
    guards = ('"failed"', '"interrupted"', '"cancelled"', '"completed_with_errors"', "bad.length ||", "!r.sources_exhausted")
    assert all(outcome.index(g) < success for g in guards)
