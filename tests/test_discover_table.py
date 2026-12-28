"""The Discover results table: what the page and its API give the shared table system."""

import json
import re

import pytest

from app.db.models import Company
from app.db.models.enums import VerificationStatus
from app.web.company_list import COMPLETENESS_LABELS, VERIFICATION_LABELS


@pytest.fixture
def campaign(client):
    """30 active companies and 5 excluded ones."""
    cid = client.get("/api/v1/campaigns").json()[0]["id"]
    with client.app.state.session_factory() as s:
        for i in range(35):
            s.add(Company(
                campaign_id=cid, name=f"Firma {i:02d} GmbH", dedupe_key=f"d{i}", country="DE", city="Unknown",
                industry="technology" if i % 3 == 0 else "unknown", domain="firma0.test" if i == 0 else None,
                verification_status=VerificationStatus.INFERRED, discovery_status="excluded" if i >= 30 else "new", is_simulated=False,
            ))
        s.commit()
    return cid


def fetch(client, cid, **params):
    return client.get(f"/api/v1/discovery/campaigns/{cid}/companies", params=params).json()


def test_rows_carry_the_company_mark(client, campaign, tmp_path, monkeypatch):
    monkeypatch.setattr("app.web.company_list.LOGO_DIR", tmp_path)
    (tmp_path / "firma0.test.svg").write_text("<svg/>")
    first, second = fetch(client, campaign, sort="name", page_size=25)["items"][:2]
    assert (first["initials"], first["logo"]) == ("F0", "/static/img/logos/firma0.test.svg")
    assert second["logo"] is None


def test_missing_headcount_stays_missing_in_the_api(client, campaign):
    row = fetch(client, campaign)["items"][0]
    assert row["employees_onsite"] is None and row["employees_company_wide"] is None and row["employees_onsite_quality"] is None


@pytest.mark.parametrize("params,total,all_total", [
    ({}, 30, 30), ({"industry": "technology"}, 10, 30), ({"include_excluded": True}, 35, 35),
    ({"include_excluded": True, "status": "excluded"}, 5, 35), ({"q": "nothing"}, 0, 30),
])
def test_filtered_count_comes_with_the_count_it_was_filtered_from(client, campaign, params, total, all_total):
    result = fetch(client, campaign, **params)
    assert (result["total"], result["all_total"]) == (total, all_total)


def test_page_uses_the_shared_table_system(client):
    html = client.get("/discovery").text
    results = html.split('class="d-results')[1].split("<!-- Run history -->")[0]
    assert 'class="data-table"' in results and "d-table" not in results
    assert re.findall(r'<option value="(\d+)">\d+ rows', results) == ["25", "50", "100"]
    assert ">Unknown<" not in results and "No source states a headcount." in results
    script = client.get("/static/js/discover-table.js").text
    assert all(label in script for label in ("On site, verified", "On site, estimated", "On site, unsupported estimate"))


def test_filters_use_the_same_labels_as_the_companies_page(client):
    html = client.get("/discovery").text
    boot = json.loads(re.search(r'id="discover-boot">(.*?)</script>', html, re.S).group(1))
    assert boot["labels"]["verification"] == VERIFICATION_LABELS and boot["labels"]["completeness"] == COMPLETENESS_LABELS
    assert set(boot["labels"]["status"]) == {"new", "needs_review", "icp_match", "excluded"}


def test_every_optional_column_can_be_hidden(client):
    html = client.get("/discovery").text
    css = client.get("/static/css/app.css").text + client.get("/static/css/discover.css").text
    columns = set(re.findall(r"toggleColumn\('(\w+)'\)", html))
    assert len(columns) == 10
    for c in columns:
        assert f'[data-hide~="{c}"] [data-col="{c}"]' in css and f'[data-last="{c}"] .data-table [data-col="{c}"]' in css, c
