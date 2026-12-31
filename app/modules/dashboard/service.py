from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.base import utc_now
from app.db.models import (
    BuyingSignal,
    Campaign,
    Company,
    CostRecord,
    CreativeAsset,
    FollowUpTask,
    HumanApproval,
    InboundLead,
    OutreachMessage,
    OutreachSequence,
    ResearchEvidence,
    VoiceCallSession,
)
from app.db.models.enums import (
    ApprovalStatus,
    CampaignStatus,
    FollowUpTaskStatus,
    PipelineStage,
    VerificationStatus,
)
from app.modules.campaigns.service import get_campaign, get_default_campaign
from app.modules.qualification.service import count_real_qualified_leads


def _count(session: Session, model, *where) -> int:
    return int(session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _split(session: Session, model, *where) -> dict[str, int]:
    return {
        "real": _count(session, model, model.is_simulated.is_(False), *where),
        "simulated": _count(session, model, model.is_simulated.is_(True), *where),
    }


def build_summary(session: Session, campaign_id: int | None = None) -> dict[str, Any]:
    """Summarise one campaign (the default one when no id is given).

    Companies, funnel, evidence, signals, messages, follow-ups and voice sessions are
    scoped to that campaign. Campaign counts, approvals, creative, inbound and costs are
    workspace-wide.
    """
    campaign: Campaign | None
    if campaign_id is not None:
        campaign = get_campaign(session, campaign_id)
    else:
        campaign = get_default_campaign(session)

    scope_id = campaign.id if campaign is not None else None
    # Excluded discovery records stay in the database for review but are not candidates: the funnel counts active ones.
    in_campaign = (Company.campaign_id == scope_id) & (
        Company.discovery_status.is_(None) | (Company.discovery_status != "excluded")
    )
    company_ids = select(Company.id).where(in_campaign)
    sequence_ids = select(OutreachSequence.id).where(OutreachSequence.campaign_id == scope_id)
    is_open_task = FollowUpTask.status.in_(
        [FollowUpTaskStatus.OPEN, FollowUpTaskStatus.IN_PROGRESS]
    )

    campaigns_total = _count(session, Campaign)
    campaigns_active = _count(session, Campaign, Campaign.status == CampaignStatus.ACTIVE)

    campaign_block: dict[str, Any] | None = None
    real_qualified = 0
    if campaign is not None:
        real_qualified = count_real_qualified_leads(session, campaign.id)
        target = campaign.target_qualified_leads
        campaign_block = {
            "id": campaign.id,
            "name": campaign.name,
            "city": campaign.city,
            "country": campaign.country,
            "radius_km": campaign.radius_km,
            "min_employees": campaign.min_employees,
            "target_qualified_leads": target,
            "duration_days": campaign.duration_days,
            "started_at": campaign.started_at,
            "ends_at": campaign.ends_at,
            "real_qualified_leads": real_qualified,
            "progress_percent": round(min(real_qualified / target, 1.0) * 100, 1) if target else 0.0,
        }

    funnel: dict[str, dict[str, int]] = {
        stage.value: {"real": 0, "simulated": 0} for stage in PipelineStage
    }
    rows = session.execute(
        select(Company.pipeline_stage, Company.is_simulated, func.count())
        .group_by(Company.pipeline_stage, Company.is_simulated)
        .where(in_campaign)
    ).all()
    for stage, simulated, n in rows:
        key = stage.value
        funnel[key]["simulated" if simulated else "real"] += int(n)

    simulated_qualified = _count(
        session,
        Company,
        in_campaign,
        Company.pipeline_stage == PipelineStage.QUALIFIED,
        Company.is_simulated.is_(True),
    )

    evidence_by_status = {s.value: 0 for s in VerificationStatus}
    for status, n in session.execute(
        select(ResearchEvidence.verification_status, func.count())
        .where(ResearchEvidence.company_id.in_(company_ids))
        .group_by(
            ResearchEvidence.verification_status
        )
    ):
        evidence_by_status[status.value] = int(n)

    signals_by_status = {s.value: 0 for s in VerificationStatus}
    for status, n in session.execute(
        select(BuyingSignal.verification_status, func.count())
        .where(BuyingSignal.company_id.in_(company_ids))
        .group_by(
            BuyingSignal.verification_status
        )
    ):
        signals_by_status[status.value] = int(n)

    costs = {"real": 0.0, "simulated": 0.0, "currency": "EUR"}
    for simulated, total in session.execute(
        select(CostRecord.is_simulated, func.coalesce(func.sum(CostRecord.amount), 0)).group_by(
            CostRecord.is_simulated
        )
    ):
        costs["simulated" if simulated else "real"] = float(total)

    companies = _split(session, Company, in_campaign)
    discovery = None
    if campaign is not None:
        from app.discovery.stats import campaign_stats

        discovery = campaign_stats(session, campaign.id)
    return {
        "discovery": discovery,
        "campaigns": {"total": campaigns_total, "active": campaigns_active},
        "campaign": campaign_block,
        "companies": {"total": sum(companies.values()), **companies},
        "funnel": funnel,
        "qualified_leads": {"real": real_qualified, "simulated": simulated_qualified},
        "evidence": {
            "total": sum(evidence_by_status.values()),
            "by_verification_status": evidence_by_status,
        },
        "signals": {
            "total": sum(signals_by_status.values()),
            "by_verification_status": signals_by_status,
        },
        "pending_approvals": _count(
            session, HumanApproval, HumanApproval.status == ApprovalStatus.PENDING
        ),
        "outreach_messages": _split(
            session, OutreachMessage, OutreachMessage.sequence_id.in_(sequence_ids)
        ),
        "open_follow_ups": _split(
            session, FollowUpTask, FollowUpTask.company_id.in_(company_ids), is_open_task
        ),
        "voice_sessions": _split(
            session, VoiceCallSession, VoiceCallSession.campaign_id == scope_id
        ),
        "creative_assets": _split(session, CreativeAsset),
        "inbound_leads": _split(session, InboundLead),
        "costs": costs,
        "generated_at": utc_now(),
    }
