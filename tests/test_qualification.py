from __future__ import annotations

import pytest

from app.db.models import CompanyLocation, CrmActivity, DecisionMaker, VoiceCallSession
from app.db.models.enums import (
    ExtractionMethod,
    PipelineStage,
    VerificationStatus,
    VoiceCallOutcome,
)
from app.db.session import create_session_factory
from app.discovery import icp
from app.discovery.pipeline import add_evidence_row
from app.modules.companies import service as cs
from app.modules.qualification import service as qs


@pytest.fixture
def session(client):
    factory = create_session_factory(client.app.state.engine)
    with factory() as s:
        yield s


@pytest.fixture
def campaign(session):
    from app.modules.campaigns.service import get_default_campaign

    return get_default_campaign(session)


def make_company(session, campaign, name="Testwerk GmbH", employees=120, industry="manufacturing", sim=False, city="Nuremberg"):
    return cs.create_company(
        session,
        campaign_id=campaign.id,
        name=name,
        industry=industry,
        city=city,
        company_wide_employee_count=employees,
        simulation_mode=sim,
    )


def add_ev(session, company, status=VerificationStatus.VERIFIED):
    return cs.add_evidence(
        session, company.id, field_name="employees", source_url="https://example.test/a",
        excerpt="about 120 staff", verification_status=status,
    )


def test_no_evidence_is_discovered(session, campaign):
    c = make_company(session, campaign)
    assert qs.evaluate_company(session, c, campaign).stage == PipelineStage.DISCOVERED


def test_simulated_evidence_does_not_count(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c, VerificationStatus.SIMULATED)
    session.refresh(c)
    assert c.pipeline_stage == PipelineStage.DISCOVERED


def test_unknown_employee_count_stays_enriched(session, campaign):
    c = make_company(session, campaign, employees=None)
    add_ev(session, c)
    ev = qs.evaluate_company(session, c, campaign)
    assert ev.stage == PipelineStage.ENRICHED
    assert ev.reason == "employee_count_unknown"
    assert c.company_wide_employee_count is None


def test_icp_matched_and_disqualified(session, campaign):
    ok = make_company(session, campaign)
    add_ev(session, ok)
    assert ok.pipeline_stage == PipelineStage.ICP_MATCHED
    small = make_company(session, campaign, name="Klein AG", employees=10)
    add_ev(session, small)
    assert small.pipeline_stage == PipelineStage.DISQUALIFIED
    wrong = make_company(session, campaign, name="Bau KG", industry="construction")
    add_ev(session, wrong)
    assert wrong.pipeline_stage == PipelineStage.DISQUALIFIED


def test_executive_alone_is_not_buyer(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c)
    cs.add_decision_maker(session, c.id, full_name="Erika Muster", role="Geschaeftsfuehrer")
    ev = qs.apply_qualification(session, c, campaign)
    assert ev.stage == PipelineStage.ICP_MATCHED
    dm = session.query(DecisionMaker).one()
    assert dm.is_purchasing_decision_maker is False
    assert dm.relevance.value == "executive_not_verified_buyer"


def test_buyer_gives_outreach_ready(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c)
    cs.add_decision_maker(session, c.id, full_name="Max Beispiel", role="HR Lead", is_purchasing_decision_maker=True)
    assert qs.apply_qualification(session, c, campaign).stage == PipelineStage.OUTREACH_READY


def test_interest_without_buyer_is_interested_and_not_qualified(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c)
    session.add(CrmActivity(company_id=c.id, campaign_id=campaign.id, activity_type="interest_confirmed",
                            title="Replied", occurred_at=qs.utc_now(), is_simulated=False))
    session.flush()
    assert qs.apply_qualification(session, c, campaign).stage == PipelineStage.INTERESTED
    assert qs.count_real_qualified_leads(session, campaign.id) == 0


def test_all_gates_qualify_real_company(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c)
    cs.add_decision_maker(session, c.id, full_name="Max Beispiel", role="HR Lead", is_purchasing_decision_maker=True)
    session.add(VoiceCallSession(company_id=c.id, campaign_id=campaign.id,
                                 outcome=VoiceCallOutcome.INTERESTED, is_simulated=False))
    session.flush()
    ev = qs.apply_qualification(session, c, campaign)
    assert ev.stage == PipelineStage.QUALIFIED
    assert c.qualified_at is not None
    assert qs.count_real_qualified_leads(session, campaign.id) == 1
    log = [a for a in session.query(CrmActivity) if a.activity_type == "stage_change"]
    assert log


def test_simulated_interest_cannot_qualify(session, campaign):
    c = make_company(session, campaign)
    add_ev(session, c)
    cs.add_decision_maker(session, c.id, full_name="Max Beispiel", role="HR", is_purchasing_decision_maker=True)
    session.add(CrmActivity(company_id=c.id, campaign_id=campaign.id, activity_type="interest_confirmed",
                            title="sim", occurred_at=qs.utc_now(), is_simulated=True))
    session.flush()
    assert qs.apply_qualification(session, c, campaign).stage == PipelineStage.OUTREACH_READY
    # simulated company with real-flagged interest also cannot qualify
    s = make_company(session, campaign, name="Sim GmbH", sim=True)
    add_ev(session, s)
    cs.add_decision_maker(session, s.id, full_name="Sim Person", role="HR", is_purchasing_decision_maker=True)
    session.add(CrmActivity(company_id=s.id, campaign_id=campaign.id, activity_type="interest_confirmed",
                            title="x", occurred_at=qs.utc_now(), is_simulated=False))
    session.flush()
    assert qs.apply_qualification(session, s, campaign).stage == PipelineStage.OUTREACH_READY
    assert qs.count_real_qualified_leads(session, campaign.id) == 0


def test_simulation_extraction_never_counts_as_real_evidence(session, campaign):
    c = make_company(session, campaign)
    cs.add_evidence(
        session, c.id, field_name="e", source_url="https://example.test", excerpt="x",
        verification_status=VerificationStatus.VERIFIED, extraction_method="simulation",
    )
    assert c.pipeline_stage == PipelineStage.DISCOVERED


def test_adders_requalify_and_label_relevance(session, campaign):
    c = make_company(session, campaign, employees=None)
    add_ev(session, c)
    assert c.pipeline_stage == PipelineStage.ENRICHED
    site = cs.add_location(session, c.id, label="Werk", city="Nuremberg", location_employee_count=80)
    assert c.pipeline_stage == PipelineStage.ENRICHED  # a bare site number is shown, but nothing supports it yet
    cs.add_evidence(session, c.id, field_name="employees:location", value_text="80", location_id=site.id,
                    source_url="https://example.test/werk", excerpt="80 staff at this plant",
                    verification_status=VerificationStatus.VERIFIED)
    assert c.pipeline_stage == PipelineStage.ICP_MATCHED
    assert c.company_wide_employee_count is None
    clerk = cs.add_decision_maker(session, c.id, full_name="A B", role="HR Assistant")
    assert clerk.relevance.value == "unknown"
    assert c.pipeline_stage == PipelineStage.ICP_MATCHED
    cs.add_decision_maker(session, c.id, full_name="C D", role="HR Lead", is_purchasing_decision_maker=True)
    assert c.pipeline_stage == PipelineStage.OUTREACH_READY


def test_evidence_reference_must_belong_to_company(session, campaign):
    from app.core.errors import NotFoundError

    a, b = make_company(session, campaign), make_company(session, campaign, name="Zweite AG")
    ev = add_ev(session, a)
    with pytest.raises(NotFoundError):
        cs.add_decision_maker(session, b.id, full_name="C D", evidence_id=ev.id)


# --- Phase 3.6: radius geography and the needs-verification result ---------------------------------
CENTER = (49.4521, 11.0767)
FUERTH = (49.4771, 10.9887)  # neighbouring town, about 7 km away
MUNICH = (48.1374, 11.5755)


def located(session, campaign, name, coords, *, status="new", confidence="address_match", quality="feature",
            onsite=None, sites=(), **kw):
    """A company with real evidence and one site at `coords`; status None means entered by hand.

    A discovered one is listed by two sources and has a clear industry, so only what a test varies stays open."""
    kw.setdefault("employees", None)
    c = make_company(session, campaign, name=name, **kw)
    c.discovery_status = status
    if status is not None:
        c.industry_confidence = "medium"
        for source in ("overpass", "wikidata"):
            add_evidence_row(session, c.id, field_name=f"discovery:{source}", source_url=f"https://{source}.test/{c.id}", excerpt="Listed",
                             value_text=name, verification=VerificationStatus.INFERRED, extraction=ExtractionMethod.DIRECTORY_PUBLIC)
    for i, (lat, lon) in enumerate([coords, *sites] if coords else []):
        session.add(CompanyLocation(company_id=c.id, label=f"Site {i}", latitude=lat, longitude=lon,
                                    dedupe_key=f"{name}{i}", location_confidence=confidence,
                                    coordinate_quality=quality, location_employee_count=onsite if i == 0 else None))
    if onsite is not None:
        # A site headcount needs evidence: a bare number on a site decides nothing (tests/test_food_and_counts.py).
        add_evidence_row(session, c.id, field_name="employees:location", source_url="https://example.test/site", value_text=str(onsite),
                         excerpt=f"{onsite} Mitarbeiter am Standort", verification=VerificationStatus.VERIFIED, extraction=ExtractionMethod.MANUAL)
    session.flush()
    session.expire(c, ["locations"])
    add_ev(session, c)
    return c, qs.evaluate_company(session, c, campaign)


def test_neighbouring_town_inside_radius_is_inside(session, campaign):
    c, ev = located(session, campaign, "Nachbar GmbH", FUERTH, city="Fürth", status=None, employees=120)
    assert (ev.geography, ev.icp_gate, ev.stage) == ("inside", "matched", PipelineStage.ICP_MATCHED)


def test_missing_city_with_site_coordinates_is_inside_and_needs_verification(session, campaign):
    c, ev = located(session, campaign, "Ohne Ort", FUERTH, city="Unknown", confidence="coordinates_only")
    assert (ev.geography, ev.icp_gate) == ("inside", "needs_verification")
    assert ev.reasons == ("site_address_unverified", "employee_count_unknown")
    assert ev.stage == c.pipeline_stage == PipelineStage.ENRICHED


def test_different_or_missing_city_without_coordinates_is_not_disqualified(session, campaign):
    for city in ("Fürth", "Unknown"):
        c, ev = located(session, campaign, f"Kein Punkt {city}", None, city=city, status=None, employees=120)
        assert (ev.icp_gate, ev.reasons) == ("needs_verification", ("location_unverified",))
        assert ev.stage == PipelineStage.ENRICHED


def test_german_spelling_of_the_campaign_city_counts_as_inside(session, campaign):
    _, ev = located(session, campaign, "Umlaut GmbH", None, city="Nürnberg", status=None, employees=120)
    assert ev.icp_gate == "matched"


def test_all_sites_outside_radius_fail_even_with_the_campaign_city_name(session, campaign):
    _, ev = located(session, campaign, "Fern AG", MUNICH, city="Nuremberg", status=None, employees=500)
    assert (ev.geography, ev.stage, ev.reasons) == ("outside", PipelineStage.DISQUALIFIED, ("outside_radius",))
    _, both = located(session, campaign, "Zwei Orte AG", MUNICH, sites=[FUERTH], city="Munich", status=None, employees=500)
    assert both.geography == "inside"


@pytest.mark.parametrize("confidence,quality", [("approximate", "place"), ("address_match", "place"), ("approximate", "item")])
def test_placeholder_position_does_not_prove_the_location(session, campaign, confidence, quality):
    _, ev = located(session, campaign, "Platzhalter AG", CENTER, city="Unknown", confidence=confidence, quality=quality, onsite=300)
    assert (ev.geography, ev.icp_gate) == ("unverified", "needs_verification")
    assert "location_unverified" in ev.reasons


def test_unknown_industry_needs_verification(session, campaign):
    _, ev = located(session, campaign, "Rätsel GmbH", FUERTH, industry="unknown", status=None, employees=120)
    assert (ev.icp_gate, ev.reasons) == ("needs_verification", ("industry_unknown",))


def test_untargeted_industry_kept_active_by_discovery_needs_a_check(session, campaign):
    c, _ = located(session, campaign, "Energie GmbH", FUERTH, industry="energy_utilities", onsite=300)
    c.industry_confidence, c.discovery_status = "low", "new"
    ev = qs.evaluate_company(session, c, campaign)
    assert (ev.icp_gate, ev.reasons) == ("needs_verification", ("industry_unconfirmed",))


def test_company_wide_count_never_confirms_a_discovered_company(session, campaign):
    _, ev = located(session, campaign, "Konzern AG", FUERTH, employees=5000)
    assert (ev.icp_gate, ev.reasons) == ("needs_verification", ("onsite_headcount_unverified",))
    c, small = located(session, campaign, "Winzig AG", FUERTH, employees=10)
    assert (c.discovery_status, c.exclusion_category) == ("excluded", "below_minimum")
    assert (small.reason, small.negative) == ("excluded_by_discovery", ("employee_count_below_minimum",))


def test_published_count_without_a_verified_site_is_not_called_unknown(session, campaign):
    c, _ = located(session, campaign, "Ohne Zuordnung GmbH", FUERTH)
    cs.add_evidence(session, c.id, field_name="employees:location", source_url="https://example.test/b",
                    excerpt="60 Mitarbeiter am Standort Erlangen", value_text="60")
    ev = qs.evaluate_company(session, c, campaign)
    assert (ev.icp_gate, ev.reasons) == ("needs_verification", ("onsite_headcount_unverified",))


@pytest.mark.parametrize("status", ["new", "needs_review", "icp_match"])
def test_a_match_follows_from_evidence_whatever_status_was_stored(session, campaign, status):
    c, ev = located(session, campaign, "Bestätigt AG", FUERTH, onsite=300, status=status)
    assert (ev.stage, ev.employee_count, c.discovery_status) == (PipelineStage.ICP_MATCHED, 300, "icp_match")


def test_site_count_outside_the_radius_does_not_match(session, campaign):
    _, ev = located(session, campaign, "Fernwerk AG", MUNICH, sites=[FUERTH], onsite=300, status="icp_match")
    assert (ev.geography, ev.icp_gate) == ("inside", "needs_verification")


def test_excluded_company_reports_the_stored_reason_everywhere(client, session, campaign):
    c, _ = located(session, campaign, "Raus GmbH", FUERTH, onsite=300)
    c.discovery_status, c.pipeline_stage = "excluded", PipelineStage.DISCOVERED
    c.exclusion_reason = "Shop or venue, not an office"
    session.commit()
    body = client.get(f"/api/v1/companies/{c.id}").json()
    q = body["qualification"]
    assert (body["discovery_status"], body["pipeline_stage"], q["stage"]) == ("excluded", "discovered", "discovered")
    assert (q["icp_gate"], q["reasons"], q["is_excluded"]) == ("failed", ["excluded_by_discovery"], True)
    for url in (f"/companies/{c.id}", f"/companies/{c.id}/drawer"):
        html = client.get(url).text
        assert "Excluded by discovery: Shop or venue, not an office" in html
        assert "excluded_by_discovery" not in html


def test_every_reason_has_a_plain_language_label():
    reasons = {v for k, v in [*vars(qs).items(), *vars(icp).items()] if k.startswith("REASON_") and isinstance(v, str)}
    assert reasons == set(qs.REASON_LABELS)
