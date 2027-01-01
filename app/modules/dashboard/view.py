"""Read-only view model for the Overview dashboard.

Everything here is derived from database rows; nothing is invented. Where a figure cannot be
computed honestly (for example cost per qualified lead with zero qualified leads) the value is
``None`` and the template renders an explicit "unavailable" state.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.i18n import _
from app.core.config_loader import AppConfig
from app.db.models import (
    AutomationRun,
    BuyingSignal,
    Company,
    CostRecord,
    CreativeAsset,
    CreativeBrief,
    FollowUpTask,
    HumanApproval,
    InboundLead,
    LeadScore,
    OutreachMessage,
    OutreachSequence,
    ResearchEvidence,
    VoiceCallSession,
)
from app.db.models.enums import (
    ApprovalStatus,
    ConfidenceLevel,
    CreativeAssetStatus,
    FollowUpTaskStatus,
    PipelineStage,
    VerificationStatus,
)
from app.discovery.headcount import SiteCount, site_counts
from app.modules.dashboard.service import build_summary

FUNNEL_STAGES: tuple[PipelineStage, ...] = (
    PipelineStage.DISCOVERED,
    PipelineStage.ENRICHED,
    PipelineStage.ICP_MATCHED,
    PipelineStage.OUTREACH_READY,
    PipelineStage.INTERESTED,
    PipelineStage.QUALIFIED,
)
STAGE_LABELS: dict[str, str] = {
    "discovered": "Discovered",
    "enriched": "Enriched",
    "icp_matched": "ICP matched",
    "outreach_ready": "Outreach ready",
    "interested": "Interested",
    "qualified": "Qualified",
    "disqualified": "Disqualified",
}
EVIDENCE_QUALITY_ORDER = ("verified", "estimated", "inferred", "unknown")
# Companies excluded by discovery stay stored for review but never appear in dashboard figures or lists.
NOT_EXCLUDED = or_(Company.discovery_status.is_(None), Company.discovery_status != "excluded")
# Internal classification verdicts are derived from evidence; they are not evidence themselves.
REAL_EVIDENCE = ~ResearchEvidence.field_name.like("verdict:%")
_CONFIDENCE_RANK = {ConfidenceLevel.LOW: 1, ConfidenceLevel.MEDIUM: 2, ConfidenceLevel.HIGH: 3}


def _pct(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator * 100, 1) if denominator else None


def build_funnel(current_real: dict[str, int], simulated: dict[str, int]) -> dict[str, Any]:
    """Stage counts (where companies are now) and cumulative counts (reached this stage or later).

    ``disqualified`` is reported separately: the stage a company had reached before being
    disqualified is not recorded, so those companies are left out of the cumulative counts.
    """
    ordered = [stage.value for stage in FUNNEL_STAGES]
    reached: dict[str, int] = {}
    running = 0
    for key in reversed(ordered):
        running += current_real.get(key, 0)
        reached[key] = running

    stages = []
    for index, key in enumerate(ordered):
        nxt = ordered[index + 1] if index + 1 < len(ordered) else None
        stages.append(
            {
                "key": key,
                "label": STAGE_LABELS[key],
                "current": current_real.get(key, 0),
                "reached": reached[key],
                "simulated_current": simulated.get(key, 0),
                "step_conversion": _pct(reached[nxt], reached[key]) if nxt else None,
                "from_start": _pct(reached[key], reached[ordered[0]]),
            }
        )
    return {
        "stages": stages,
        "max_reached": max((s["reached"] for s in stages), default=0),
        "disqualified": {
            "real": current_real.get("disqualified", 0),
            "simulated": simulated.get("disqualified", 0),
        },
        "total_real": sum(current_real.get(k, 0) for k in [*ordered, "disqualified"]),
    }


def _evidence_quality(session: Session, campaign_id: int | None) -> dict[str, Any]:
    counts = {key: 0 for key in EVIDENCE_QUALITY_ORDER}
    simulated = 0
    rows = session.execute(
        select(
            ResearchEvidence.verification_status,
            Company.is_simulated,
            func.count(),
        )
        .join(Company, Company.id == ResearchEvidence.company_id)
        .where(Company.campaign_id == campaign_id, NOT_EXCLUDED, REAL_EVIDENCE)
        .group_by(ResearchEvidence.verification_status, Company.is_simulated)
    ).all()
    for status, company_simulated, n in rows:
        if company_simulated or status == VerificationStatus.SIMULATED:
            simulated += int(n)
        else:
            counts[status.value] += int(n)
    real_total = sum(counts.values())
    return {
        "segments": [
            {"key": key, "count": counts[key], "percent": _pct(counts[key], real_total)}
            for key in EVIDENCE_QUALITY_ORDER
        ],
        "real_total": real_total,
        "simulated": simulated,
    }


def _confidence_label(evidence: list[ResearchEvidence]) -> str | None:
    ranks = [_CONFIDENCE_RANK[e.confidence_level] for e in evidence if e.confidence_level]
    if not ranks:
        return None
    mean = sum(ranks) / len(ranks)
    return "low" if mean < 1.67 else "medium" if mean < 2.34 else "high"


def _onsite_employees(company: Company, campaign_city: str | None) -> SiteCount | None:
    """The site headcount to show, with its quality: the campaign-city site when recorded, otherwise the largest site."""
    counted = [loc for loc in company.locations if loc.location_employee_count is not None]
    if not counted:
        return None
    city = (campaign_city or "").strip().lower()
    local = [loc for loc in counted if (loc.city or "").strip().lower() == city]
    pool = local or counted
    largest = max(pool, key=lambda loc: loc.location_employee_count)
    known = site_counts(company, company.research_evidence)
    return next(c for c in known if (c.location_id, c.count) == (largest.id, largest.location_employee_count))


def _top_companies(
    session: Session, campaign_id: int | None, campaign_city: str | None, config: AppConfig, limit: int
) -> list[dict[str, Any]]:
    companies = list(
        session.scalars(
            select(Company)
            .outerjoin(LeadScore, LeadScore.company_id == Company.id)
            .where(Company.campaign_id == campaign_id, NOT_EXCLUDED)
            # Rank in the database: loading every company with its evidence only to keep a few is slow.
            .order_by(LeadScore.score.is_(None), func.round(LeadScore.score).desc(), func.lower(Company.name))
            .limit(limit)
            .options(
                selectinload(Company.locations),
                selectinload(Company.research_evidence),
                selectinload(Company.buying_signals),
                selectinload(Company.lead_score),
            )
        )
    )
    from app.discovery.service import site_address

    labels = {i.key: i.label_en for i in config.industries.industries}
    rows = []
    for company in companies:
        score = company.lead_score
        place = site_address(company)
        onsite = _onsite_employees(company, campaign_city)
        canteen = company.canteen_status.value
        if canteen == "unknown":
            known = [loc.canteen_status.value for loc in company.locations if loc.canteen_status.value != "unknown"]
            canteen = known[0] if known else "unknown"
        rows.append(
            {
                "id": company.id,
                "name": company.name,
                "domain": company.domain,
                "industry": None if company.industry in (None, "", "unknown") else labels.get(company.industry, company.industry.replace("_", " ").title()),
                "postal_code": place["postal_code"],
                "city": place["city"],
                "onsite_employees": onsite.count if onsite else None,
                "onsite_employees_quality": onsite.quality if onsite else None,
                "onsite_employees_label": onsite.quality_label if onsite else None,
                "employees_company_wide": company.company_wide_employee_count,
                "verification_status": company.verification_status.value,
                "canteen_status": canteen,
                "signals": len(company.buying_signals),
                "confidence": _confidence_label([e for e in company.research_evidence if not e.field_name.startswith("verdict:")]),
                "score": round(score.score) if score else None,
                "tier": score.tier.value if score else None,
                "stage": company.pipeline_stage.value,
                "stage_label": STAGE_LABELS[company.pipeline_stage.value],
                "stage_order": list(STAGE_LABELS).index(company.pipeline_stage.value),
                "is_simulated": company.is_simulated or (score.is_simulated if score else False),
                "needs_review": company.verification_status != VerificationStatus.VERIFIED,
            }
        )
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["name"].lower()))
    return rows[:limit]


def _action_center(session: Session, campaign_id: int | None) -> dict[str, Any]:
    in_campaign = Company.campaign_id == campaign_id
    real = Company.is_simulated.is_(False)
    missing_evidence = int(
        session.scalar(
            select(func.count())
            .select_from(Company)
            .where(in_campaign, real, NOT_EXCLUDED)
            .where(~select(ResearchEvidence.id).where(ResearchEvidence.company_id == Company.id).exists())
        )
        or 0
    )
    needs_verification = int(
        session.scalar(
            select(func.count())
            .select_from(Company)
            .where(in_campaign, real, NOT_EXCLUDED, Company.verification_status != VerificationStatus.VERIFIED)
        )
        or 0
    )
    message_ids = select(OutreachMessage.id).where(
        OutreachMessage.sequence_id.in_(
            select(OutreachSequence.id).where(OutreachSequence.campaign_id == campaign_id)
        )
    )
    pending = int(
        session.scalar(
            select(func.count())
            .select_from(HumanApproval)
            .where(HumanApproval.status == ApprovalStatus.PENDING, HumanApproval.message_id.in_(message_ids))
        )
        or 0
    )
    open_tasks = int(
        session.scalar(
            select(func.count())
            .select_from(FollowUpTask)
            .where(
                FollowUpTask.company_id.in_(select(Company.id).where(in_campaign)),
                FollowUpTask.is_simulated.is_(False),
                FollowUpTask.status.in_([FollowUpTaskStatus.OPEN, FollowUpTaskStatus.IN_PROGRESS]),
            )
        )
        or 0
    )
    return {
        "pending_approvals": pending,
        "open_follow_ups": open_tasks,
        "missing_evidence": missing_evidence,
        "needs_verification": needs_verification,
    }


# Only evidence a person would care about; verdicts, raw map records and rejected values stay out of the feed.
ACTIVITY_FIELDS = {
    "address": "Address", "website": "Website", "legal_name": "Registered name", "industry": "Industry",
    "sourced:canteen": "Canteen statement", "sourced:decision_maker": "Decision-maker",
    "sourced:site_employees": "Headcount on site", "sourced:company_employees": "Company headcount",
    "sourced:headquarters": "Headquarters",
}


def _recent_activity(session: Session, campaign_id: int | None, limit: int) -> list[dict[str, Any]]:
    in_campaign_ids = select(Company.id).where(Company.campaign_id == campaign_id)
    events: list[dict[str, Any]] = []

    def add(kind: str, label: str, title: str, at, simulated: bool, href: str | None = None) -> None:
        events.append(
            {"kind": kind, "label": label, "title": title, "at": at, "simulated": simulated, "href": href}
        )

    for run in session.scalars(
        select(AutomationRun)
        .where(or_(AutomationRun.campaign_id == campaign_id, AutomationRun.campaign_id.is_(None)))
        .order_by(AutomationRun.started_at.desc())
        .limit(limit)
    ):
        kind = "discovery" if "discover" in run.job_name.lower() else "automation"
        add(kind, "Discovery run" if kind == "discovery" else "Automation run",
            f"{_(run.job_name.replace('_', ' ').capitalize())} ({_(run.status.value)})", run.started_at, run.is_simulated)
    for company in session.scalars(
        select(Company).where(Company.campaign_id == campaign_id, NOT_EXCLUDED).order_by(Company.created_at.desc()).limit(limit)
    ):
        add("company", "Company added", company.name, company.created_at, company.is_simulated, f"/companies/{company.id}")
    for ev, name, sim in session.execute(
        select(ResearchEvidence, Company.name, Company.is_simulated)
        .join(Company, Company.id == ResearchEvidence.company_id)
        .where(Company.campaign_id == campaign_id, NOT_EXCLUDED, REAL_EVIDENCE, ResearchEvidence.field_name.in_(ACTIVITY_FIELDS))
        .order_by(ResearchEvidence.retrieved_at.desc())
        .limit(limit)
    ):
        add("enrichment", "Company enrichment", f"{name}: {_(ACTIVITY_FIELDS[ev.field_name])}", ev.retrieved_at,
            sim or ev.verification_status == VerificationStatus.SIMULATED, f"/companies/{ev.company_id}")
    for sig, name, sim in session.execute(
        select(BuyingSignal, Company.name, Company.is_simulated)
        .join(Company, Company.id == BuyingSignal.company_id)
        .where(Company.campaign_id == campaign_id)
        .order_by(BuyingSignal.detected_at.desc())
        .limit(limit)
    ):
        add("signal", "Buying signal detected", f"{name}: {sig.title}", sig.detected_at,
            sim or sig.verification_status == VerificationStatus.SIMULATED, f"/companies/{sig.company_id}")
    for score, name in session.execute(
        select(LeadScore, Company.name)
        .join(Company, Company.id == LeadScore.company_id)
        .where(Company.campaign_id == campaign_id)
        .order_by(LeadScore.updated_at.desc())
        .limit(limit)
    ):
        add("scoring", "Lead scoring", f"{name}: {round(score.score)} / 100", score.updated_at, score.is_simulated,
            f"/companies/{score.company_id}")
    # One line per company: a sequence is many messages, and listing each would push everything else out of the feed.
    for company_id, name, written, simulated in session.execute(
        select(Company.id, Company.name, func.max(OutreachMessage.created_at), func.max(OutreachMessage.is_simulated))
        .join(OutreachSequence, OutreachSequence.company_id == Company.id)
        .join(OutreachMessage, OutreachMessage.sequence_id == OutreachSequence.id)
        .where(OutreachSequence.campaign_id == campaign_id)
        .group_by(Company.id, Company.name)
        .order_by(func.max(OutreachMessage.created_at).desc())
        .limit(limit)
    ):
        add("outreach", "Outreach drafts written", name, written, bool(simulated), f"/companies/{company_id}")
    for approval in session.scalars(
        select(HumanApproval)
        .where(HumanApproval.decided_at.is_not(None))
        .order_by(HumanApproval.decided_at.desc())
        .limit(limit)
    ):
        add("approval", "Human approval", f"{approval.entity_type.replace('_', ' ')} {approval.status.value.replace('_', ' ')}",
            approval.decided_at, False)
    for call, name in session.execute(
        select(VoiceCallSession, Company.name)
        .join(Company, Company.id == VoiceCallSession.company_id)
        .where(VoiceCallSession.campaign_id == campaign_id)
        .order_by(VoiceCallSession.created_at.desc())
        .limit(limit)
    ):
        add("voice", "Voice simulation" if call.is_simulated else "Voice call",
            f"{name}: {call.outcome.value.replace('_', ' ')}", call.created_at, call.is_simulated)
    for asset in session.scalars(
        select(CreativeAsset)
        .join(CreativeBrief, CreativeBrief.id == CreativeAsset.brief_id)
        .where(CreativeBrief.campaign_id == campaign_id)
        .order_by(CreativeAsset.created_at.desc())
        .limit(limit)
    ):
        add("creative", "Creative generation", f"{asset.asset_type} ({asset.status.value.replace('_', ' ')})",
            asset.created_at, asset.is_simulated)
    for lead in session.scalars(select(InboundLead).order_by(InboundLead.created_at.desc()).limit(limit)):
        add("inbound", "Inbound submission", lead.company_name, lead.created_at, lead.is_simulated)

    events.sort(key=lambda e: e["at"], reverse=True)
    return events[:limit]


def _campaign_cost(session: Session, campaign_id: int | None) -> dict[str, float]:
    costs = {"real": 0.0, "simulated": 0.0}
    for simulated, total in session.execute(
        select(CostRecord.is_simulated, func.coalesce(func.sum(CostRecord.amount), 0))
        .where(CostRecord.campaign_id == campaign_id)
        .group_by(CostRecord.is_simulated)
    ):
        costs["simulated" if simulated else "real"] = float(total)
    return costs


def _awaiting_review(session: Session, campaign_id: int | None, matched: Sequence[int]) -> int:
    """Matches found by research whose company record has not reached ICP matched yet."""
    if not matched:
        return 0
    before_match = (PipelineStage.DISCOVERED, PipelineStage.ENRICHED)
    return int(session.scalar(select(func.count()).select_from(Company).where(
        Company.id.in_(matched), Company.campaign_id == campaign_id, NOT_EXCLUDED,
        Company.is_simulated.is_(False), Company.pipeline_stage.in_(before_match))) or 0)


def _engine(session: Session, campaign_id: int | None) -> dict[str, int]:
    """What each build has produced so far for one campaign. Simulated companies are left out of the outreach count;
    practice calls are simulations by nature and are counted as such."""
    drafts, draft_companies = session.execute(
        select(func.count(), func.count(OutreachSequence.company_id.distinct()))
        .select_from(OutreachMessage)
        .join(OutreachSequence, OutreachSequence.id == OutreachMessage.sequence_id)
        .where(OutreachSequence.campaign_id == campaign_id, OutreachMessage.is_simulated.is_(False))
    ).one()
    creatives, angles = session.execute(
        select(func.count(), func.count(CreativeBrief.angle_key.distinct()))
        .select_from(CreativeAsset)
        .join(CreativeBrief, CreativeBrief.id == CreativeAsset.brief_id)
        .where(CreativeBrief.campaign_id == campaign_id,
               CreativeAsset.status.not_in([CreativeAssetStatus.REJECTED, CreativeAssetStatus.ARCHIVED]))
    ).one()
    calls = session.scalar(select(func.count()).select_from(VoiceCallSession)
                           .where(VoiceCallSession.campaign_id == campaign_id))
    enquiries = session.scalar(select(func.count()).select_from(InboundLead))
    return {"drafts": int(drafts or 0), "draft_companies": int(draft_companies or 0), "creatives": int(creatives or 0),
            "angles": int(angles or 0), "calls": int(calls or 0), "enquiries": int(enquiries or 0)}


def build_dashboard(
    session: Session, config: AppConfig, campaign_id: int | None = None, *, research: Mapping[str, Any] | None = None,
    top_limit: int = 25, activity_limit: int = 12,
) -> dict[str, Any]:
    summary = build_summary(session, campaign_id)
    campaign = summary["campaign"]
    scope_id = campaign["id"] if campaign else None
    funnel = build_funnel(
        {k: v["real"] for k, v in summary["funnel"].items()},
        {k: v["simulated"] for k, v in summary["funnel"].items()},
    )
    stages = {s["key"]: s for s in funnel["stages"]}
    qualified = summary["qualified_leads"]["real"]
    costs = _campaign_cost(session, scope_id)
    actions = _action_center(session, scope_id)

    target = campaign["target_qualified_leads"] if campaign else 0
    remaining = max(target - qualified, 0) if campaign else None
    cost_per_lead = round(costs["real"] / qualified, 2) if qualified > 0 else None

    kpis = [
        {"key": "discovered", "icon": "building", "label": "Companies discovered",
         "value": funnel["total_real"], "support": f"{summary['companies']['simulated']} simulated (not counted)",
         "tip": "Real companies recorded for this campaign, at any stage, including disqualified. Simulated records are excluded."},
        {"key": "icp", "icon": "target", "label": "Accepted matches",
         "value": stages["icp_matched"]["reached"],
         "support": f"{_pct(stages['icp_matched']['reached'], stages['discovered']['reached'])}% of discovered"
         if stages["discovered"]["reached"] else "No discovered companies yet",
         "tip": "Companies whose record reached ICP matched: a person accepted the facts. Research matches wait here until then."},
        {"key": "qualified", "icon": "badge-check", "label": "Qualified leads",
         "value": qualified, "support": f"of {target} target" if campaign else "No campaign",
         "tip": "Real companies that match the ICP, have a named decision-maker and showed genuine interest. Simulated interactions never count."},
        {"key": "approvals", "icon": "clipboard-check", "label": "Pending approvals",
         "value": actions["pending_approvals"], "support": "Awaiting human review",
         "tip": "Outreach messages of this campaign waiting for a human decision. Nothing is sent: approval only marks a text as agreed."},
        {"key": "cost", "icon": "wallet", "label": "Total campaign cost",
         "value": costs["real"], "money": True,
         "support": f"{costs['simulated']:.2f} EUR simulated (not included)" if costs["simulated"] else ("Real, non-simulated costs only" if costs["real"] else "No cost recorded"),
         "tip": "Sum of real cost records attached to this campaign. Simulated costs are excluded."},
        {"key": "cpl", "icon": "calculator", "label": "Cost per qualified lead",
         "value": cost_per_lead, "money": True, "unavailable": cost_per_lead is None,
         "support": "Total real cost / real qualified leads" if cost_per_lead is not None else "Needs at least one qualified lead",
         "tip": "Real campaign cost divided by real qualified leads. Shown as unavailable while there are no qualified leads."},
    ]

    return {
        "summary": summary,
        "campaign": campaign,
        "remaining_leads": remaining,
        "kpis": kpis,
        "research": research,
        "research_waiting": _awaiting_review(session, scope_id, research["ids"] if research else ()),
        "funnel": funnel,
        "evidence_quality": _evidence_quality(session, scope_id),
        "top_companies": _top_companies(
            session, scope_id, campaign["city"] if campaign else None, config, top_limit
        ),
        "activity": _recent_activity(session, scope_id, activity_limit),
        "actions": actions,
        "engine": _engine(session, scope_id),
        "has_companies": summary["companies"]["total"] > 0,
    }
