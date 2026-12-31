"""What the database really holds, next to the forecast. Simulated and actual records are counted apart and never added up."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Company, CostRecord, CrmActivity, InboundLead, OutreachMessage, OutreachSequence, VoiceCallSession
from app.db.models.enums import CrmStatus, OutreachMessageStatus, PipelineStage, VoiceCallOutcome, VoiceSessionStatus
from app.modules.qualification.service import INTEREST_ACTIVITY_TYPE, count_real_qualified_leads

REPLIED = (CrmStatus.CALLBACK, CrmStatus.INTERESTED, CrmStatus.APPOINTMENT_BOOKED)
CONTACTED = (*REPLIED, CrmStatus.CONTACTED, CrmStatus.NOT_INTERESTED)


def _side(session: Session, campaign_id: int, simulated: bool) -> dict[str, Any]:
    in_campaign = (Company.campaign_id == campaign_id) & (Company.discovery_status.is_(None) | (Company.discovery_status != "excluded"))
    companies = select(Company.id).where(in_campaign)

    def ids(statement) -> set[int]:
        return set(session.scalars(statement)) - {None}

    written = ids(select(OutreachSequence.company_id).join(OutreachMessage, OutreachMessage.sequence_id == OutreachSequence.id).where(
        OutreachSequence.company_id.in_(companies), OutreachMessage.status == OutreachMessageStatus.SENT, OutreachMessage.is_simulated.is_(simulated)))
    calls = select(VoiceCallSession.company_id).where(VoiceCallSession.company_id.in_(companies), VoiceCallSession.is_simulated.is_(simulated))
    called = ids(calls.where(VoiceCallSession.status == VoiceSessionStatus.COMPLETED))
    interested = ids(calls.where(VoiceCallSession.outcome == VoiceCallOutcome.INTERESTED)) | ids(select(CrmActivity.company_id).where(
        CrmActivity.company_id.in_(companies), CrmActivity.activity_type == INTEREST_ACTIVITY_TYPE, CrmActivity.is_simulated.is_(simulated)))

    in_crm = select(CrmActivity.company_id).where(CrmActivity.company_id.in_(companies), CrmActivity.is_simulated.is_(simulated))
    contacted = written | called | ids(in_crm.where(CrmActivity.crm_status.in_(CONTACTED)))
    entries = select(InboundLead.company_id).where(InboundLead.is_simulated.is_(simulated))
    interested |= ids(in_crm.where(CrmActivity.crm_status.in_(REPLIED))) | ids(entries)

    def number(model, *where) -> int:
        return int(session.scalar(select(func.count()).select_from(model).where(model.is_simulated.is_(simulated), *where)) or 0)

    qualified = number(Company, in_campaign, Company.pipeline_stage == PipelineStage.QUALIFIED) if simulated else count_real_qualified_leads(session, campaign_id)
    spent = float(session.scalar(select(func.sum(CostRecord.amount)).where(CostRecord.is_simulated.is_(simulated))) or 0)
    return {"found": number(Company, in_campaign), "contacted": len(contacted), "replied": len(interested) + number(InboundLead, InboundLead.company_id.is_(None)), "qualified": qualified,
            "total": spent, "cost": spent / qualified if qualified and spent else None}


def read_actuals(session: Session, campaign_id: int | None) -> dict[str, dict[str, Any]]:
    """Companies count per campaign; calculator entries and costs belong to the whole workspace."""
    if campaign_id is None:
        nothing = {"found": 0, "contacted": 0, "replied": 0, "qualified": 0, "total": 0.0, "cost": None}
        return {"simulated": nothing, "actual": dict(nothing)}
    return {"simulated": _side(session, campaign_id, True), "actual": _side(session, campaign_id, False)}
