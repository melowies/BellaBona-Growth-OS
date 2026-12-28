import pytest

NAV_ROUTES = ["/", "/discovery", "/companies", "/outreach", "/voice", "/creative", "/crm", "/lead-magnet", "/analytics", "/settings"]
PLACEHOLDERS = ["/outreach", "/voice", "/creative", "/crm", "/lead-magnet", "/analytics"]


@pytest.mark.parametrize("path", NAV_ROUTES + ["/partials/overview"])
def test_pages_return_200(client, path):
    assert client.get(path).status_code == 200


def test_shell_has_ten_nav_entries_and_simulation_badge(client):
    html = client.get("/").text
    assert html.count('class="nav-item') == 10
    assert "Simulation mode" in html


@pytest.mark.parametrize("path", PLACEHOLDERS)
def test_placeholders_marked_planned(client, path):
    assert "Planned" in client.get(path).text


def test_overview_empty_state_has_no_companies(client):
    html = client.get("/partials/overview").text
    assert "No companies yet" in html


def test_companies_empty_state(client):
    assert "No companies yet" in client.get("/companies").text


def test_settings_prints_env_var_names_not_values(client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-value")
    html = client.get("/settings").text
    assert "GEMINI_API_KEY" in html
    assert "super-secret-value" not in html


def test_unknown_page_renders_html_404_and_api_stays_json(client):
    r = client.get("/nope")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]
    r = client.get("/api/v1/companies/9999")
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_company_list_and_detail_show_unknowns_and_escape_html(client):
    campaign_id = client.get("/api/v1/campaigns").json()[0]["id"]
    created = client.post(
        "/api/v1/companies",
        json={
            "campaign_id": campaign_id,
            "name": "<script>x</script> Testfirma",
            "industry": "manufacturing",
            "city": "Nuremberg",
        },
    )
    assert created.status_code == 201
    company_id = created.json()["id"]
    evidence = client.post(
        f"/api/v1/companies/{company_id}/evidence",
        json={
            "field_name": "industry",
            "source_url": "https://example.test/a",
            "excerpt": "Fictional excerpt",
            "verification_status": "verified",
        },
    )
    assert evidence.status_code == 201

    listing = client.get("/companies").text
    assert f'href="/companies/{company_id}"' in listing
    assert "simulated" in listing

    response = client.get(f"/companies/{company_id}")
    assert response.status_code == 200
    assert "<script>x</script>" not in response.text
    assert "Fictional excerpt" in response.text
    assert "badge-verified" in response.text
    assert "Not known" in response.text
    assert "Not scored" in response.text


def test_missing_company_renders_html_404(client):
    response = client.get("/companies/9999")
    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
