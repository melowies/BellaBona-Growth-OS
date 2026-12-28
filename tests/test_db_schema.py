from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.cli import main as cli_main
from app.db.base import Base
from app.db.bootstrap import init_db
from app.db.migrations import (
    CURRENT_SCHEMA_VERSION,
    current_schema_version,
    get_applied_versions,
    run_migrations,
)
from app.db.models import (
    ENTITY_MODELS,
    AutomationRun,
    BuyingSignal,
    Campaign,
    CanteenStatus,
    Company,
    CompanyLocation,
    CostRecord,
    CreativeAsset,
    CreativeBrief,
    CrmActivity,
    DecisionMaker,
    DecisionMakerRelevance,
    FollowUpTask,
    HumanApproval,
    InboundLead,
    LeadScore,
    OutreachMessage,
    OutreachSequence,
    PipelineStage,
    ResearchEvidence,
    ScoreTier,
    VerificationStatus,
    VoiceCallSession,
    company_dedupe_key,
    decision_maker_dedupe_key,
    location_dedupe_key,
    normalize_company_name,
)
from app.db.session import create_engine_from_settings, create_session_factory
from app.settings import Settings

# Phase 3 infrastructure tables: not business entities, so they are outside the 18-entity registry.
DISCOVERY_TABLES = {"discovery_run_companies", "discovery_runs", "discovery_events", "search_cities", "http_cache"}
EXPECTED_TABLES = {
    "campaigns",
    "companies",
    "company_locations",
    "decision_makers",
    "research_evidence",
    "buying_signals",
    "lead_scores",
    "outreach_sequences",
    "outreach_messages",
    "human_approvals",
    "crm_activities",
    "follow_up_tasks",
    "voice_call_sessions",
    "creative_briefs",
    "creative_assets",
    "inbound_leads",
    "cost_records",
    "automation_runs",
}

SIMULATED_TABLES = {
    "companies",
    "lead_scores",
    "outreach_sequences",
    "outreach_messages",
    "crm_activities",
    "voice_call_sessions",
    "creative_assets",
    "inbound_leads",
    "follow_up_tasks",
    "cost_records",
    "automation_runs",
}


def _engine_and_factory(settings: Settings):
    engine = create_engine_from_settings(settings)
    run_migrations(engine)
    return engine, create_session_factory(engine)


def _make_campaign(session: Session, *, name: str = "Test Campaign", city: str = "Nuremberg") -> Campaign:
    campaign = Campaign(
        name=name,
        city=city.lower(),
        country="Germany",
        radius_km=25,
        min_employees=50,
        target_qualified_leads=20,
        duration_days=30,
        meal_price_min_eur=7.90,
        meal_price_max_eur=10.40,
        weekly_menu_dishes=25,
        target_industries=["manufacturing"],
        persona_keys=["hr_benefits"],
    )
    session.add(campaign)
    session.flush()
    return campaign


def _make_company(
    session: Session,
    campaign: Campaign,
    *,
    name: str = "Muster GmbH",
    city: str = "Nuremberg",
) -> Company:
    company = Company(
        campaign=campaign,
        name=name,
        industry="manufacturing",
        city=city,
        country="Germany",
        dedupe_key=company_dedupe_key(name, city),
    )
    session.add(company)
    session.flush()
    return company


def _make_evidence(
    session: Session,
    company: Company,
    *,
    fingerprint: str = "a" * 64,
    location: CompanyLocation | None = None,
) -> ResearchEvidence:
    evidence = ResearchEvidence(
        company=company,
        location=location,
        field_name="company_wide_employee_count",
        value_text="120",
        source_url="https://example.test/imprint",
        excerpt="More than 120 employees at the Nuremberg site.",
        verification_status=VerificationStatus.VERIFIED,
        extraction_method="website_imprint",
        confidence_level="high",
        confidence_score=0.9,
        fingerprint=fingerprint,
    )
    session.add(evidence)
    session.flush()
    return evidence


def test_init_db_creates_all_18_entities_and_is_idempotent(test_settings: Settings) -> None:
    first = init_db(test_settings)
    assert first.schema_version == CURRENT_SCHEMA_VERSION == 4
    assert first.campaign_created is True
    assert first.campaign_name == "Bella&Bona Nuremberg Lunch Benefits Campaign"

    engine = create_engine_from_settings(test_settings)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert EXPECTED_TABLES.issubset(tables)
        assert len(EXPECTED_TABLES) == 18
        assert "schema_migrations" in tables
        assert len(tables - {"schema_migrations"} - DISCOVERY_TABLES) == 18
        assert current_schema_version(engine) == 4
        assert get_applied_versions(engine) == [1, 2, 3, 4]
        assert engine.connect().execute(text("PRAGMA foreign_keys")).scalar() == 1
    finally:
        engine.dispose()

    second = init_db(test_settings)
    assert second.schema_version == 4
    assert second.campaign_created is False
    assert second.campaign_id == first.campaign_id

    engine = create_engine_from_settings(test_settings)
    try:
        assert get_applied_versions(engine) == [1, 2, 3, 4]
        factory = create_session_factory(engine)
        with factory() as session:
            assert session.scalar(select(func.count()).select_from(Campaign)) == 1
            assert session.scalar(select(func.count()).select_from(Company)) == 0
    finally:
        engine.dispose()


def test_models_registry_contains_18_entities_with_simulation_flags() -> None:
    assert len(ENTITY_MODELS) == 18
    table_names = {model.__tablename__ for model in ENTITY_MODELS}
    assert table_names == EXPECTED_TABLES
    assert set(Base.metadata.tables) - DISCOVERY_TABLES == EXPECTED_TABLES
    for model in ENTITY_MODELS:
        columns = set(model.__table__.columns.keys())
        assert {"id", "created_at", "updated_at"}.issubset(columns)
        if model.__tablename__ in SIMULATED_TABLES:
            assert "is_simulated" in columns
            assert model.__table__.c.is_simulated.server_default is not None
    assert "is_simulated" not in Campaign.__table__.columns
    assert "is_simulated" not in CreativeBrief.__table__.columns


def test_seed_default_campaign_matches_config_without_fabricated_data(
    test_settings: Settings,
) -> None:
    init_db(test_settings)
    engine = create_engine_from_settings(test_settings)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            campaign = session.scalar(select(Campaign).where(Campaign.is_default.is_(True)))
            assert campaign is not None
            assert campaign.name == "Bella&Bona Nuremberg Lunch Benefits Campaign"
            assert campaign.city == "nuremberg"
            assert campaign.country == "Germany"
            assert campaign.radius_km == 25
            assert campaign.min_employees == 50
            assert campaign.target_qualified_leads == 20
            assert campaign.duration_days == 30
            assert campaign.meal_price_min_eur == pytest.approx(7.90)
            assert campaign.meal_price_max_eur == pytest.approx(10.40)
            assert campaign.weekly_menu_dishes == 25
            assert set(campaign.target_industries) >= {
                "manufacturing", "logistics", "healthcare", "it_services",
                "professional_services", "finance_insurance",
            }
            assert set(campaign.persona_keys) >= {"hr_benefits", "office_workplace", "finance_controlling"}
            assert campaign.status.value == "active"
            assert campaign.started_at is not None
            assert campaign.ends_at == campaign.started_at + timedelta(days=30)
            assert campaign.config_snapshot["city"]["key"] == "nuremberg"
            assert campaign.created_at.tzinfo == timezone.utc
            for model in ENTITY_MODELS:
                if model is Campaign:
                    continue
                assert session.scalar(select(func.count()).select_from(model)) == 0
    finally:
        engine.dispose()


def test_persistence_across_two_independent_sessions(test_settings: Settings) -> None:
    init_db(test_settings)
    engine, factory = _engine_and_factory(test_settings)
    with factory() as session:
        campaign = session.scalar(select(Campaign).where(Campaign.is_default.is_(True)))
        assert campaign is not None
        company = _make_company(session, campaign)
        location = CompanyLocation(
            company=company,
            label="Headquarters",
            street="Hauptstrasse 1",
            postal_code="90402",
            city="Nuremberg",
            country="Germany",
            is_headquarters=True,
            dedupe_key=location_dedupe_key("Hauptstrasse 1", "90402", "Nuremberg"),
        )
        session.add(location)
        session.flush()
        evidence = _make_evidence(session, company, location=location)
        decision_maker = DecisionMaker(
            company=company,
            full_name="Anna Schmidt",
            role="Head of HR",
            is_purchasing_decision_maker=True,
            relevance=DecisionMakerRelevance.PURCHASING_DECISION_MAKER,
            verification_status=VerificationStatus.VERIFIED,
            evidence=evidence,
            dedupe_key=decision_maker_dedupe_key("Anna Schmidt", "Head of HR"),
        )
        signal = BuyingSignal(
            company=company,
            evidence=evidence,
            signal_type="hiring_food_role",
            title="Hiring a canteen manager",
            strength=4,
            verification_status=VerificationStatus.VERIFIED,
            fingerprint="b" * 64,
        )
        score = LeadScore(
            company=company,
            score=82.5,
            tier=ScoreTier.HOT,
            scoring_version="1.0",
            components={"icp_fit": 30},
            explanation={"summary": "fixture"},
        )
        session.add_all([decision_maker, signal, score])
        session.commit()
        ids = {
            "campaign": campaign.id,
            "company": company.id,
            "location": location.id,
            "evidence": evidence.id,
            "dm": decision_maker.id,
            "signal": signal.id,
            "score": score.id,
        }
    engine.dispose()

    engine2 = create_engine_from_settings(test_settings)
    try:
        factory2 = create_session_factory(engine2)
        with factory2() as session:
            company = session.get(Company, ids["company"])
            assert company is not None
            assert company.campaign.id == ids["campaign"]
            assert company.campaign.name == "Bella&Bona Nuremberg Lunch Benefits Campaign"
            assert company.locations[0].label == "Headquarters"
            assert company.decision_makers[0].full_name == "Anna Schmidt"
            assert company.decision_makers[0].is_purchasing_decision_maker is True
            assert company.decision_makers[0].evidence_id == ids["evidence"]
            assert company.research_evidence[0].field_name == "company_wide_employee_count"
            assert company.research_evidence[0].verification_status == VerificationStatus.VERIFIED
            assert company.research_evidence[0].location_id == ids["location"]
            assert company.research_evidence[0].extraction_method.value == "website_imprint"
            assert company.buying_signals[0].strength == 4
            assert company.lead_score is not None
            assert company.lead_score.score == pytest.approx(82.5)
            assert company.lead_score.tier == ScoreTier.HOT
            for obj in (company, company.locations[0], company.research_evidence[0]):
                assert isinstance(obj.created_at, datetime)
                assert isinstance(obj.updated_at, datetime)
                assert obj.created_at.tzinfo == timezone.utc
                assert obj.updated_at.tzinfo == timezone.utc
    finally:
        engine2.dispose()


def test_duplicates_raise_integrity_error(test_settings: Settings) -> None:
    init_db(test_settings)
    engine, factory = _engine_and_factory(test_settings)
    try:
        with factory() as session:
            campaign = _make_campaign(session)
            company = _make_company(session, campaign)
            location = CompanyLocation(
                company=company,
                label="HQ",
                dedupe_key=location_dedupe_key("Street 1", "90402", "Nuremberg"),
            )
            session.add(location)
            session.flush()
            _make_evidence(session, company, fingerprint="c" * 64)
            session.add(
                DecisionMaker(
                    company=company,
                    full_name="Max Mustermann",
                    role="CEO",
                    dedupe_key=decision_maker_dedupe_key("Max Mustermann", "CEO"),
                )
            )
            session.commit()

            session.add(
                Campaign(
                    name=campaign.name,
                    city="nuremberg",
                    country="Germany",
                    radius_km=25,
                    min_employees=50,
                    target_qualified_leads=20,
                    duration_days=30,
                    meal_price_min_eur=7.9,
                    meal_price_max_eur=10.4,
                    weekly_menu_dishes=25,
                    target_industries=[],
                    persona_keys=[],
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                Company(
                    campaign_id=campaign.id,
                    name="Muster GmbH",
                    industry="manufacturing",
                    city="Nuremberg",
                    country="Germany",
                    dedupe_key=company_dedupe_key("Muster GmbH", "Nuremberg"),
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            company = session.get(Company, company.id)
            session.add(
                ResearchEvidence(
                    company_id=company.id,
                    field_name="city",
                    value_text="Nuremberg",
                    source_url="https://example.test",
                    excerpt="fixture",
                    fingerprint="c" * 64,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            company = session.get(Company, company.id)
            session.add(
                CompanyLocation(
                    company_id=company.id,
                    label="Duplicate",
                    dedupe_key=location_dedupe_key("Street 1", "90402", "Nuremberg"),
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            company = session.get(Company, company.id)
            session.add(
                DecisionMaker(
                    company_id=company.id,
                    full_name="Max Mustermann",
                    role="CEO",
                    dedupe_key=decision_maker_dedupe_key("Max Mustermann", "CEO"),
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            other_campaign = _make_campaign(session, name="Second Campaign", city="Berlin")
            _make_company(session, other_campaign, name="Muster GmbH", city="Nuremberg")
            session.commit()
    finally:
        engine.dispose()


def test_foreign_keys_are_enforced(test_settings: Settings) -> None:
    engine, factory = _engine_and_factory(test_settings)
    try:
        with factory() as session:
            session.add(
                Company(
                    campaign_id=99999,
                    name="Orphan GmbH",
                    industry="manufacturing",
                    city="Nuremberg",
                    country="Germany",
                    dedupe_key="orphan|nuremberg",
                )
            )
            with pytest.raises((IntegrityError, OperationalError)):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()


def test_check_constraints_reject_invalid_values(test_settings: Settings) -> None:
    init_db(test_settings)
    engine, factory = _engine_and_factory(test_settings)
    try:
        with factory() as session:
            campaign = _make_campaign(session)
            company = _make_company(session, campaign)
            session.commit()
            company_id = company.id
            campaign_id = campaign.id

            with pytest.raises(IntegrityError):
                session.execute(
                    text(
                        "INSERT INTO companies (campaign_id, name, industry, city, country, "
                        "dedupe_key, canteen_status, created_at, updated_at) VALUES "
                        "(:cid, 'Bad', 'manufacturing', 'Nuremberg', 'Germany', 'bad', "
                        "'bogus', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                    ),
                    {"cid": campaign_id},
                )
            session.rollback()

            session.add(
                BuyingSignal(
                    company_id=company_id,
                    signal_type="test",
                    title="Invalid strength",
                    strength=9,
                    fingerprint="d" * 64,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                LeadScore(
                    company_id=company_id,
                    score=101,
                    tier=ScoreTier.HOT,
                    scoring_version="1.0",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            session.add(
                ResearchEvidence(
                    company_id=company_id,
                    field_name="x",
                    source_url="https://example.test",
                    excerpt="x",
                    confidence_score=1.5,
                    fingerprint="e" * 64,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()


def test_db_level_defaults_and_unknown_values(test_settings: Settings) -> None:
    init_db(test_settings)
    engine, factory = _engine_and_factory(test_settings)
    try:
        with factory() as session:
            campaign = session.scalar(select(Campaign).where(Campaign.is_default.is_(True)))
            assert campaign is not None
            campaign_id = campaign.id

        with engine.begin() as connection:
            ts = "2026-01-01 00:00:00.000000"
            connection.execute(
                text(
                    "INSERT INTO companies (campaign_id, name, industry, city, country, "
                    "dedupe_key, created_at, updated_at) VALUES (:cid, 'Defaults GmbH', "
                    "'manufacturing', 'Nuremberg', 'Germany', 'defaults|nuremberg', :ts, :ts)"
                ),
                {"cid": campaign_id, "ts": ts},
            )
            company_id = connection.execute(
                text("SELECT id FROM companies WHERE dedupe_key = 'defaults|nuremberg'")
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO decision_makers (company_id, full_name, dedupe_key, "
                    "created_at, updated_at) VALUES (:cid, 'Max Muster', 'max muster|', :ts, :ts)"
                ),
                {"cid": company_id, "ts": ts},
            )
            connection.execute(
                text(
                    "INSERT INTO voice_call_sessions (company_id, campaign_id, transcript, "
                    "created_at, updated_at) VALUES (:cid, :camp, '[]', :ts, :ts)"
                ),
                {"cid": company_id, "camp": campaign_id, "ts": ts},
            )
            connection.execute(
                text(
                    "INSERT INTO outreach_sequences (campaign_id, company_id, persona_key, channel, "
                    "name, created_at, updated_at) VALUES (:camp, :cid, 'hr_benefits', 'email', "
                    "'Test', :ts, :ts)"
                ),
                {"cid": company_id, "camp": campaign_id, "ts": ts},
            )
            company_row = connection.execute(
                text(
                    "SELECT company_wide_employee_count, canteen_status, pipeline_stage, "
                    "is_simulated, verification_status, legal_name FROM companies WHERE id = :id"
                ),
                {"id": company_id},
            ).one()
            assert company_row == (None, "unknown", "discovered", 0, "unknown", None)

            dm_row = connection.execute(
                text(
                    "SELECT is_purchasing_decision_maker, relevance, verification_status "
                    "FROM decision_makers"
                )
            ).one()
            assert dm_row == (0, "unknown", "unknown")

            voice_row = connection.execute(
                text("SELECT is_simulated, status, outcome, transcript FROM voice_call_sessions")
            ).one()
            assert voice_row == (1, "pending", "pending", "[]")

            sequence_row = connection.execute(
                text("SELECT status, is_simulated FROM outreach_sequences")
            ).one()
            assert sequence_row == ("draft", 0)

        with factory() as session:
            company = session.scalar(select(Company).where(Company.name == "Defaults GmbH"))
            assert company is not None
            assert company.company_wide_employee_count is None
            assert company.canteen_status == CanteenStatus.UNKNOWN
            assert company.pipeline_stage == PipelineStage.DISCOVERED
            assert company.is_simulated is False
            assert company.verification_status == VerificationStatus.UNKNOWN
            assert company.decision_makers[0].is_purchasing_decision_maker is False
    finally:
        engine.dispose()


def test_cascade_behaviour_on_company_and_campaign_delete(test_settings: Settings) -> None:
    init_db(test_settings)
    engine, factory = _engine_and_factory(test_settings)
    try:
        with factory() as session:
            campaign = session.scalar(select(Campaign).where(Campaign.is_default.is_(True)))
            assert campaign is not None
            company = _make_company(session, campaign)
            location = CompanyLocation(
                company=company,
                label="HQ",
                dedupe_key=location_dedupe_key(None, None, None),
            )
            session.add(location)
            session.flush()
            evidence = _make_evidence(session, company, fingerprint="f" * 64, location=location)
            dm = DecisionMaker(
                company=company,
                full_name="Max Mustermann",
                evidence=evidence,
                dedupe_key=decision_maker_dedupe_key("Max Mustermann", None),
            )
            signal = BuyingSignal(
                company=company,
                evidence=evidence,
                signal_type="test",
                title="Signal",
                strength=3,
                fingerprint="1" * 64,
            )
            score = LeadScore(
                company=company,
                score=50,
                tier=ScoreTier.WARM,
                scoring_version="1.0",
            )
            sequence = OutreachSequence(
                campaign=campaign,
                company=company,
                decision_maker=dm,
                persona_key="hr_benefits",
                channel="email",
                name="Default sequence",
            )
            message = OutreachMessage(
                sequence=sequence,
                step_number=1,
                channel="email",
                subject="Hello",
                body="Fixture body",
            )
            approval = HumanApproval(
                entity_type="outreach_message",
                entity_id=1,
                message=message,
            )
            activity = CrmActivity(
                company=company,
                campaign=campaign,
                activity_type="stage_change",
                title="Changed stage",
            )
            task = FollowUpTask(
                company=company,
                decision_maker=dm,
                sequence=sequence,
                title="Call back",
                due_at=datetime.now(timezone.utc) + timedelta(days=2),
            )
            call = VoiceCallSession(company=company, campaign=campaign, decision_maker=dm)
            brief = CreativeBrief(
                campaign=campaign,
                channel="linkedin",
                objective="Test objective",
                audience="Test audience",
                key_message="Test message",
            )
            asset = CreativeAsset(
                brief=brief, asset_type="copy", format="post", content_text="Fixture"
            )
            cost = CostRecord(
                campaign=campaign,
                company=company,
                category="test",
                description="Fixture cost",
                amount=10,
            )
            run = AutomationRun(job_name="test-job", campaign=campaign)
            inbound = InboundLead(
                company_name="Inbound GmbH",
                contact_name="Contact",
                email="contact@example.test",
                city="Nuremberg",
                source="lead_magnet",
            )
            session.add_all(
                [signal, score, approval, activity, task, call, asset, cost, run, inbound]
            )
            session.commit()
            ids = {
                "campaign": campaign.id,
                "company": company.id,
                "evidence": evidence.id,
                "sequence": sequence.id,
                "message": message.id,
                "brief": brief.id,
                "asset": asset.id,
                "cost": cost.id,
                "run": run.id,
                "inbound": inbound.id,
            }

            session.delete(company)
            session.commit()

            assert session.get(Company, ids["company"]) is None
            assert session.get(ResearchEvidence, ids["evidence"]) is None
            assert session.get(OutreachSequence, ids["sequence"]) is None
            assert session.get(OutreachMessage, ids["message"]) is None
            assert session.scalar(select(func.count()).select_from(CompanyLocation)) == 0
            assert session.scalar(select(func.count()).select_from(DecisionMaker)) == 0
            assert session.scalar(select(func.count()).select_from(BuyingSignal)) == 0
            assert session.scalar(select(func.count()).select_from(LeadScore)) == 0
            assert session.scalar(select(func.count()).select_from(HumanApproval)) == 0
            assert session.scalar(select(func.count()).select_from(CrmActivity)) == 0
            assert session.scalar(select(func.count()).select_from(FollowUpTask)) == 0
            assert session.scalar(select(func.count()).select_from(VoiceCallSession)) == 0
            cost = session.get(CostRecord, ids["cost"])
            assert cost is not None and cost.company_id is None
            assert session.get(CreativeBrief, ids["brief"]) is not None
            assert session.get(CreativeAsset, ids["asset"]) is not None
            assert session.get(InboundLead, ids["inbound"]) is not None

            campaign = session.get(Campaign, ids["campaign"])
            session.delete(campaign)
            session.commit()

            assert session.get(Campaign, ids["campaign"]) is None
            assert session.get(CreativeBrief, ids["brief"]) is None
            assert session.get(CreativeAsset, ids["asset"]) is None
            cost = session.get(CostRecord, ids["cost"])
            run = session.get(AutomationRun, ids["run"])
            assert cost is not None and cost.campaign_id is None
            assert run is not None and run.campaign_id is None and run.is_simulated is False
    finally:
        engine.dispose()


def test_dedupe_key_normalisation() -> None:
    assert normalize_company_name("Müller GmbH & Co. KG") == "müller"
    assert normalize_company_name("Acme AG") == "acme"
    assert normalize_company_name("Bella&Bona UG") == "bella bona"
    assert company_dedupe_key("Muster GmbH", "Nuremberg") == "muster|nuremberg"
    assert company_dedupe_key("MUSTER mbH", "nuremberg") == "muster|nuremberg"
    assert location_dedupe_key("Hauptstr. 1", "90402", "Nuremberg") == "hauptstr 1|90402|nuremberg"
    assert decision_maker_dedupe_key("Anna  Schmidt", "Head of HR") == "anna schmidt|head of hr"
    assert decision_maker_dedupe_key("Anna Schmidt", None) == "anna schmidt|"


def test_cli_db_subcommands(tmp_path, monkeypatch, capsys) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite:///{(tmp_path / 'cli.db').as_posix()}",
        log_dir=str(tmp_path / "logs"),
        config_dir="config",
    )
    monkeypatch.setattr("app.cli.get_settings", lambda: settings)

    assert cli_main(["init-db"]) == 0
    out = capsys.readouterr().out
    assert "Database initialized" in out
    assert "schema_version: 4" in out
    assert "created" in out

    assert cli_main(["init-db"]) == 0
    out = capsys.readouterr().out
    assert "already exists" in out

    assert cli_main(["migrate"]) == 0
    out = capsys.readouterr().out
    assert "Migrations complete" in out
    assert "schema_version: 4" in out

    assert cli_main(["seed-default-campaign"]) == 0
    out = capsys.readouterr().out
    assert "Default campaign already exists" in out

    engine = create_engine_from_settings(settings)
    try:
        assert current_schema_version(engine) == 4
        assert inspect(engine).get_table_names().count("companies") == 1
    finally:
        engine.dispose()
