"""Seed EXPLICITLY FICTIONAL data into an ISOLATED database for visual layout testing.

Never run this against the normal application database. The script refuses the default
database file and any database that already contains companies. Every company is named
"[VISUAL TEST] ..." so it cannot be mistaken for research.

Usage (PowerShell):
    .venv\\Scripts\\python.exe scripts\\seed_visual_fixtures.py --database-url sqlite:///data/visual_test.db
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import func, select  # noqa: E402

from app.db.base import utc_now  # noqa: E402
from app.db.bootstrap import init_db  # noqa: E402
from app.db.models import (  # noqa: E402
    AutomationRun, Campaign, Company, CostRecord, CrmActivity, FollowUpTask, HumanApproval, InboundLead,
    LeadScore, OutreachMessage, OutreachSequence, VoiceCallSession,
)
from app.db.models.enums import (  # noqa: E402
    ApprovalStatus, AutomationRunStatus, CanteenStatus, ConfidenceLevel, FollowUpTaskStatus,
    OutreachMessageStatus, PipelineStage as S, ScoreTier, VerificationStatus as V, VoiceCallOutcome,
    VoiceSessionStatus,
)
from app.db.session import create_engine_from_settings, create_session_factory  # noqa: E402
from app.modules.companies.service import add_evidence, add_location, add_signal, create_company  # noqa: E402
from app.settings import Settings  # noqa: E402

TAG = "[VISUAL TEST]"
# (name, industry, stage, employees at site, canteen, evidence statuses, signals, score, simulated)
FIXTURES = [
    ("Beispielwerk Technik GmbH", "industrial", S.QUALIFIED, 420, CanteenStatus.NONE, [V.VERIFIED, V.VERIFIED, V.ESTIMATED], 3, 86, False),
    ("Musterbank Franken AG", "finance_insurance", S.INTERESTED, 310, CanteenStatus.EXTERNAL_PROVIDER, [V.VERIFIED, V.INFERRED], 2, 78, False),
    ("Fiktiv Software Nord GmbH", "technology", S.OUTREACH_READY, 180, CanteenStatus.UNKNOWN, [V.ESTIMATED, V.ESTIMATED], 2, 71, False),
    ("Testmedia Verlag KG", "media", S.OUTREACH_READY, 95, CanteenStatus.NONE, [V.VERIFIED], 1, 64, False),
    ("Demo Pharma Labor GmbH", "pharma", S.ICP_MATCHED, 260, CanteenStatus.IN_HOUSE, [V.INFERRED, V.UNKNOWN], 1, 52, False),
    ("Probe Beratung Partner mbB", "professional_services", S.ICP_MATCHED, 70, CanteenStatus.UNKNOWN, [V.ESTIMATED], 0, 47, False),
    ("Platzhalter Logistik GmbH", "logistics", S.ENRICHED, None, CanteenStatus.UNKNOWN, [V.UNKNOWN], 0, None, False),
    ("Attrappe Maschinenbau AG", "manufacturing", S.ENRICHED, 55, CanteenStatus.UNKNOWN, [V.INFERRED], 1, None, False),
    ("Scheinfirma Cloud GmbH", "it_services", S.DISCOVERED, None, CanteenStatus.UNKNOWN, [], 0, None, False),
    ("Dummy Klinik Services GmbH", "healthcare", S.DISCOVERED, None, CanteenStatus.UNKNOWN, [], 0, None, False),
    ("Kulisse Versicherung SE", "finance_insurance", S.DISQUALIFIED, 40, CanteenStatus.IN_HOUSE, [V.VERIFIED], 0, 18, False),
    ("Simulierte Muster GmbH", "technology", S.INTERESTED, 200, CanteenStatus.NONE, [V.SIMULATED, V.SIMULATED], 2, 75, True),
    ("Simulierte Beispiel AG", "pharma", S.QUALIFIED, 330, CanteenStatus.NONE, [V.SIMULATED], 1, 80, True),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True)
    args = parser.parse_args()
    if args.database_url.replace("\\", "/").endswith("data/growth_os.db"):
        print("Refusing: this is the normal application database. Use a separate file.")
        return 2

    settings = Settings(_env_file=None, database_url=args.database_url, log_dir=str(ROOT / "logs"), config_dir=str(ROOT / "config"))
    init_db(settings)
    engine = create_engine_from_settings(settings)
    factory = create_session_factory(engine)
    now = utc_now()
    try:
        with factory() as session:
            if session.scalar(select(func.count()).select_from(Company)):
                print("Refusing: database already contains companies.")
                return 2
            campaign = session.scalar(select(Campaign).order_by(Campaign.is_default.desc()))
            first_company = None
            forced_stages = []
            for i, (name, industry, stage, employees, canteen, ev, signals, score, simulated) in enumerate(FIXTURES):
                company = create_company(
                    session, campaign_id=campaign.id, name=f"{TAG} {name}", industry=industry, city="Nuremberg",
                    postal_code=f"9040{i % 9}", simulation_mode=simulated, canteen_status=canteen,
                    company_wide_employee_count=(employees * 3 if employees else None),
                    verification_status=V.SIMULATED if simulated else V.UNKNOWN,
                )
                forced_stages.append((company, stage))
                first_company = first_company or company
                if employees is not None:
                    add_location(session, company.id, label="Nuremberg site", city="Nuremberg",
                                 location_employee_count=employees, canteen_status=canteen, is_headquarters=True)
                for j, status in enumerate(ev):
                    add_evidence(
                        session, company.id, field_name=["employee_count", "canteen_status", "industry"][j % 3],
                        source_url=f"https://example.test/visual-test/{i}/{j}", excerpt="Fictional excerpt for layout testing.",
                        verification_status=status,
                        confidence_level=[ConfidenceLevel.HIGH, ConfidenceLevel.MEDIUM, ConfidenceLevel.LOW][j % 3],
                    )
                for k in range(signals):
                    add_signal(session, company.id, signal_type="fictional_signal", title=f"Fictional signal {k + 1}",
                               strength=3, verification_status=V.SIMULATED if simulated else V.ESTIMATED)
                if stage in (S.QUALIFIED, S.INTERESTED) and not simulated:
                    session.add(CrmActivity(company_id=company.id, campaign_id=campaign.id, activity_type="interest_confirmed",
                                            title=f"{TAG} fictional confirmed interest", is_simulated=False))
                if score is not None:
                    tier = ScoreTier.HOT if score >= 70 else ScoreTier.WARM if score >= 45 else ScoreTier.COLD
                    session.add(LeadScore(company_id=company.id, score=score, tier=tier, scoring_version="visual-test",
                                          components={}, explanation={}, is_simulated=simulated))
            session.flush()
            # Services recompute stages as data is added; force the intended mix last (layout test only).
            for company, stage in forced_stages:
                company.pipeline_stage = stage
            session.flush()

            seq = OutreachSequence(campaign_id=campaign.id, company_id=first_company.id, persona_key="hr_benefits",
                                   channel="email", name=f"{TAG} sequence", is_simulated=True)
            session.add(seq); session.flush()
            msg = OutreachMessage(sequence_id=seq.id, step_number=1, channel="email", subject=f"{TAG} draft subject",
                                  body="Fictional draft body.", language="de", status=OutreachMessageStatus.PENDING_APPROVAL, is_simulated=True)
            session.add(msg); session.flush()
            session.add(HumanApproval(entity_type="outreach_message", entity_id=msg.id, message_id=msg.id, status=ApprovalStatus.PENDING))
            session.add(FollowUpTask(company_id=first_company.id, title=f"{TAG} follow-up", due_at=now + timedelta(days=2),
                                     status=FollowUpTaskStatus.OPEN, is_simulated=False))
            session.add(VoiceCallSession(company_id=first_company.id, campaign_id=campaign.id, status=VoiceSessionStatus.COMPLETED,
                                         outcome=VoiceCallOutcome.INTERESTED, is_simulated=True, transcript=[], started_at=now))
            session.add(AutomationRun(job_name="visual_test_discovery", campaign_id=campaign.id, status=AutomationRunStatus.SUCCEEDED,
                                      started_at=now - timedelta(hours=2), is_simulated=True))
            session.add(InboundLead(company_name=f"{TAG} Eingang GmbH", contact_name="Fiktiv Person", email="fiktiv@example.test",
                                    city="Nuremberg", source="visual_test", consent_given=True, is_simulated=True))
            for amount, desc in ((12.50, "Fictional search API usage"), (7.25, "Fictional model usage")):
                session.add(CostRecord(campaign_id=campaign.id, category="visual_test", description=f"{TAG} {desc}",
                                       amount=amount, currency="EUR", incurred_at=now, is_simulated=False))
            session.commit()
        print(f"Seeded {len(FIXTURES)} fictional companies into {args.database_url}")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
