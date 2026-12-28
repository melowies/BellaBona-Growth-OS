from __future__ import annotations


def default_campaign_id(client):
    return client.get("/api/v1/campaigns").json()[0]["id"]


def company_payload(cid, **kw):
    body = {"campaign_id": cid, "name": "Testwerk GmbH", "industry": "manufacturing", "city": "Nuremberg",
            "company_wide_employee_count": 120}
    body.update(kw)
    return body


def test_docs_and_openapi(client):
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


def test_campaigns_create_get_404_409(client):
    default = client.get("/api/v1/campaigns").json()
    assert len(default) == 1
    d = default[0]
    assert (d["city"], d["min_employees"], d["target_qualified_leads"], d["duration_days"]) == ("nuremberg", 50, 20, 30)
    assert client.get(f"/api/v1/campaigns/{d['id']}").status_code == 200
    assert client.get("/api/v1/campaigns/9999").status_code == 404
    r = client.post("/api/v1/campaigns", json={"city": "berlin"})
    assert r.status_code == 201
    assert r.json()["city"] == "berlin"
    assert client.post("/api/v1/campaigns", json={"city": "berlin"}).status_code == 409
    assert client.post("/api/v1/campaigns", json={"city": "atlantis"}).status_code == 422


def test_company_create_duplicate_and_detail(client):
    cid = default_campaign_id(client)
    r = client.post("/api/v1/companies", json=company_payload(cid))
    assert r.status_code == 201
    body = r.json()
    assert body["pipeline_stage"] == "discovered"
    assert body["is_simulated"] is True
    assert body["qualification"]["stage"] == "discovered"
    dup = client.post("/api/v1/companies", json=company_payload(cid, name="Testwerk"))
    assert dup.status_code == 409
    other = client.post("/api/v1/campaigns", json={"city": "berlin"}).json()["id"]
    assert client.post("/api/v1/companies", json=company_payload(other)).status_code == 201
    assert client.get(f"/api/v1/companies/{body['id']}").status_code == 200
    assert client.get("/api/v1/companies/9999").status_code == 404
    assert client.post("/api/v1/companies", json=company_payload(9999, name="X")).status_code == 404
    assert len(client.get(f"/api/v1/companies?campaign_id={cid}").json()) == 1
    assert client.get("/api/v1/companies?stage=qualified").json() == []


def test_unknown_employee_count_stays_null(client):
    cid = default_campaign_id(client)
    payload = company_payload(cid)
    payload.pop("company_wide_employee_count")
    body = client.post("/api/v1/companies", json=payload).json()
    assert body["company_wide_employee_count"] is None
    assert body["canteen_status"] == "unknown"


def test_evidence_flow(client):
    cid = default_campaign_id(client)
    company = client.post("/api/v1/companies", json=company_payload(cid)).json()
    ev = {"field_name": "employees", "source_url": "https://example.test/x", "excerpt": "120 staff",
          "verification_status": "verified", "confidence_level": "high", "confidence_score": 0.9}
    r = client.post(f"/api/v1/companies/{company['id']}/evidence", json=ev)
    assert r.status_code == 201
    eid = r.json()["id"]
    assert len(r.json()["fingerprint"]) == 64
    assert client.post(f"/api/v1/companies/{company['id']}/evidence", json=ev).status_code == 409
    assert client.get(f"/api/v1/evidence/{eid}").status_code == 200
    assert client.get("/api/v1/evidence/9999").status_code == 404
    assert len(client.get(f"/api/v1/companies/{company['id']}/evidence").json()) == 1
    assert client.post("/api/v1/companies/9999/evidence", json=ev).status_code == 404
    bad = dict(ev, confidence_score=3, excerpt="other")
    assert client.post(f"/api/v1/companies/{company['id']}/evidence", json=bad).status_code == 422
    detail = client.get(f"/api/v1/companies/{company['id']}").json()
    assert detail["pipeline_stage"] == "icp_matched"
    assert len(detail["research_evidence"]) == 1


def test_dashboard_zero_state(client):
    s = client.get("/api/v1/dashboard/summary").json()
    assert s["companies"]["total"] == 0
    assert s["qualified_leads"] == {"real": 0, "simulated": 0}
    assert s["campaign"]["target_qualified_leads"] == 20
    assert s["campaign"]["progress_percent"] == 0
    assert s["evidence"]["total"] == 0
    assert s["pending_approvals"] == 0
    assert s["costs"]["real"] == 0 and s["costs"]["simulated"] == 0
    assert "generated_at" in s
    cid = default_campaign_id(client)
    client.post("/api/v1/companies", json=company_payload(cid))
    s = client.get("/api/v1/dashboard/summary").json()
    assert s["funnel"]["discovered"]["simulated"] == 1
    assert s["funnel"]["discovered"]["real"] == 0


def test_system_endpoints(client):
    caps = client.get("/api/v1/capabilities").json()
    assert caps["ai"]["mode"] == "disabled" and caps["ai"]["configured"] is False
    assert caps["database"]["dialect"] == "sqlite"
    assert "sk-" not in str(caps)
    sim = client.get("/api/v1/simulation").json()
    assert sim["enabled"] is True
    assert "email_send" in sim["prohibited_external_actions"]
    cfg = client.get("/api/v1/config/campaign").json()
    assert cfg["min_employees"] == 50
    cities = client.get("/api/v1/config/cities").json()
    assert {c["key"] for c in cities["cities"]} >= {"nuremberg", "berlin", "hamburg"}
    assert client.get("/api/v1/health").json()["db"] == "ok"


def test_campaign_rejects_unknown_config_keys(client):
    for body in ({"target_industries": ["nonsense"]}, {"persona_keys": ["zz"]}, {"target_industries": []}):
        assert client.post("/api/v1/campaigns", json={"city": "berlin", **body}).status_code == 422
    assert len(client.get("/api/v1/campaigns").json()) == 1


def test_company_rejects_bad_input(client):
    cid = default_campaign_id(client)
    for bad in ({"name": "   "}, {"name": "!!!"}, {"website": "x" * 501}, {"employees": 5}):
        assert client.post("/api/v1/companies", json=company_payload(cid, **bad)).status_code == 422


def test_evidence_rejects_blank_excerpt_and_mislabelled_simulation(client):
    company = client.post("/api/v1/companies", json=company_payload(default_campaign_id(client))).json()
    url = f"/api/v1/companies/{company['id']}/evidence"
    ev = {"field_name": "e", "source_url": "https://example.test", "excerpt": "x", "verification_status": "verified"}
    assert client.post(url, json={**ev, "excerpt": "  "}).status_code == 422
    assert client.post(url, json={**ev, "extraction_method": "simulation"}).status_code == 422
    assert client.post(url, json={**ev, "location_id": 77}).status_code == 404


def test_dashboard_is_scoped_and_404s_for_unknown_campaign(client):
    assert client.get("/api/v1/dashboard/summary?campaign_id=999").status_code == 404
    cid = default_campaign_id(client)
    company = client.post("/api/v1/companies", json=company_payload(cid)).json()
    client.post(
        f"/api/v1/companies/{company['id']}/evidence",
        json={"field_name": "e", "source_url": "https://example.test", "excerpt": "x"},
    )
    other = client.post("/api/v1/campaigns", json={"city": "berlin"}).json()["id"]
    mine = client.get(f"/api/v1/dashboard/summary?campaign_id={cid}").json()
    theirs = client.get(f"/api/v1/dashboard/summary?campaign_id={other}").json()
    assert (mine["companies"]["total"], mine["evidence"]["total"]) == (1, 1)
    assert (theirs["companies"]["total"], theirs["evidence"]["total"]) == (0, 0)
