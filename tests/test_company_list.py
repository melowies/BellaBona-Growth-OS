"""The Companies page: paging, filters, sorting, and the list state that survives opening a company."""

import re
from html import unescape

import pytest

from app.db.models import Company
from app.db.models.enums import PipelineStage, VerificationStatus
from app.web.company_list import ListState, company_initials, company_logo


@pytest.fixture
def companies(client):
    """120 active companies and 3 excluded ones."""
    cid = client.get("/api/v1/campaigns").json()[0]["id"]
    with client.app.state.session_factory() as s:
        for i in range(123):
            has_site = i % 4 == 0
            s.add(Company(
                campaign_id=cid, name=f"Firma {i:03d}", dedupe_key=f"t{i}", country="DE", city="Fürth" if i % 2 else "Unknown",
                industry="technology" if i % 3 == 0 else "unknown", domain=f"firma{i}.test" if has_site else None,
                website=f"https://firma{i}.test/" if has_site else None,
                company_wide_employee_count=i if i % 10 == 0 else None,
                verification_status=VerificationStatus.VERIFIED if i % 5 == 0 else VerificationStatus.INFERRED,
                pipeline_stage=PipelineStage.ENRICHED if i % 5 == 0 else PipelineStage.DISCOVERED,
                discovery_status="excluded" if i >= 120 else "new", is_simulated=False,
            ))
        s.commit()
    return cid


def names(html):
    return re.findall(r'class="co-name"[^>]*>([^<]+)</a>', html)


def count(html):
    return re.search(r'class="list-count"[^>]*>([^<]+)<', html).group(1).strip()


def test_page_sizes_and_paging_never_render_more_than_100_rows(client, companies):
    assert len(names(client.get("/companies").text)) == 25
    for size, expected in (("50", 50), ("100", 100), ("5000", 25), ("abc", 25), ("0", 25), ("-1", 25)):
        assert len(names(client.get(f"/companies?size={size}").text)) == expected
    seen = [n for p in (1, 2) for n in names(client.get(f"/companies?size=100&page={p}").text)]
    assert seen == [f"Firma {i:03d}" for i in range(120)]
    last = client.get("/companies?size=50&page=999").text
    assert "Page 3 of 3" in last and len(names(last)) == 20


@pytest.mark.parametrize("query,expected", [
    ("q=firma+01", 10), ("q=firma8.test", 1), ("q=f%C3%BCrth", 60), ("industry=technology", 40), ("industry=unknown", 80),
    ("verification=verified", 24), ("completeness=missing_website", 90), ("stage=enriched", 24),
    ("filter=needs_verification", 96), ("filter=missing_evidence", 120), ("industry=technology&verification=verified", 8),
])
def test_filters_match_the_database(client, companies, query, expected):
    html = client.get(f"/companies?{query}").text
    assert count(html) == f"{expected} of 120 companies"
    assert "Remove filter" in html and "Clear all" in html


def test_excluded_companies_are_separate(client, companies):
    html = client.get("/companies?excluded=true").text
    assert names(html) == ["Firma 120", "Firma 121", "Firma 122"] and count(html) == "3 excluded companies"
    assert names(client.get("/companies?q=firma+120").text) == []


def test_sorting_keeps_unknown_values_last_both_ways(client, companies):
    assert names(client.get("/companies?sort=employees&dir=desc").text)[:2] == ["Firma 110", "Firma 100"]
    ascending = names(client.get("/companies?sort=employees&dir=asc").text)
    assert ascending[:2] == ["Firma 000", "Firma 010"] and ascending[12] == "Firma 001"
    assert 'aria-sort="descending"' in client.get("/companies?sort=name&dir=desc").text
    assert names(client.get("/companies?sort=drop+table").text)[0] == "Firma 000"


def test_state_survives_opening_a_company_and_going_back(client, companies):
    query = "q=firma&industry=technology&completeness=low&sort=employees&dir=desc&size=25&page=2"
    listing = client.get(f"/companies?{query}").text
    link = unescape(re.search(r'class="co-name" href="([^"]+)"', listing).group(1))
    back = unescape(re.search(r'class="breadcrumb-back" href="([^"]+)"', client.get(link).text).group(1))
    path, anchor = back.split("#")
    restored = client.get(path).text
    assert names(listing) and names(restored) == names(listing) and f'id="{anchor}"' in restored
    assert ListState.from_query(path.split("?")[1]) == ListState.from_query(query)


@pytest.mark.parametrize("back", ["https://evil.test", "//evil.test/x", 'q="><script>&x=//evil', "page=" + "9" * 40, "javascript:alert(1)"])
def test_back_link_only_leads_to_the_list(client, companies, back):
    r = client.get("/companies/1", params={"back": back})
    href = re.search(r'class="breadcrumb-back" href="([^"]+)"', r.text).group(1)
    assert r.status_code == 200 and re.fullmatch(r"/companies(\?q=[^/:\"<>]*)?#co-1", href)


def test_address_bar_gets_the_canonical_state(client, companies):
    r = client.get("/companies?q=&industry=&stage=enriched&sort=name&dir=asc&size=50&filter=&junk=1", headers={"HX-Request": "true"})
    assert r.headers["HX-Push-Url"] == "/companies?stage=enriched&size=50"
    assert "HX-Push-Url" not in client.get("/companies?stage=enriched").headers
    # Refreshing the list that is already open adds no history entry.
    same = client.get("/companies?stage=enriched", headers={"HX-Request": "true", "HX-Current-URL": "http://testserver/companies?stage=enriched"})
    assert same.headers["HX-Push-Url"] == "false"


def test_unknown_values_are_explained_dashes(client, companies):
    body = client.get("/companies").text.split("<tbody")[1].split("</tbody>")[0]
    assert "No source states a headcount." in body and ">Unknown<" not in body


def test_search_text_is_escaped(client, companies):
    html = client.get("/companies", params={"q": '"><script>alert(1)</script>'}).text
    assert "<script>alert(1)" not in html and "No companies match." in html


@pytest.mark.parametrize("name,expected", [
    ("Meissner Bolte & Partner GbR", "MB"), ("DATEV eG", "DA"), ('"RIBE" Richard Bergner', "RR"), ("101 Haar-Center", "1H"),
    ("E. Engelhardt Elektro", "EE"), ("Überlandwerk Öl AG", "ÜÖ"), ("GmbH", "GM"), ("!!!", "?"), ("", "?"),
])
def test_initials(name, expected):
    assert company_initials(name) == expected


def test_logo_only_from_a_local_file(tmp_path, monkeypatch):
    monkeypatch.setattr("app.web.company_list.LOGO_DIR", tmp_path)
    (tmp_path / "firma.test.png").write_bytes(b"x")
    assert company_logo("firma.test") == "/static/img/logos/firma.test.png"
    assert [company_logo(d) for d in (None, "", "other.test", "../firma.test", "a/b")] == [None] * 5
