from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.db.base import utc_now
from app.db.models import (
    Campaign,
    Company,
    CrmActivity,
    DecisionMaker,
    ExtractionMethod,
    PipelineStage,
    ResearchEvidence,
    VerificationStatus,
    VoiceCallOutcome,
    VoiceCallSession,
)
from app.discovery import headcount, icp

INTEREST_ACTIVITY_TYPE = "interest_confirmed"
INTEREST_WITHDRAWN_ACTIVITY_TYPE = "interest_withdrawn"  # a later genuine refusal ends the interest confirmed before it
STAGE_CHANGE_ACTIVITY_TYPE = "stage_change"

ICP_MATCHED = "matched"
ICP_FAILED = "failed"
ICP_NEEDS_VERIFICATION = "needs_verification"
GATE_MATCHED = "matched"
GATE_NOT_MATCHED = "not_matched"
GATE_CONFIRMED = "confirmed"
GATE_NONE = "none"

REASON_NO_EVIDENCE = "no_evidence"
REASON_EXCLUDED_BY_DISCOVERY = "excluded_by_discovery"

REASON_LABELS: dict[str, str] = {
    REASON_NO_EVIDENCE: "No research evidence recorded yet",
    REASON_EXCLUDED_BY_DISCOVERY: "Excluded by discovery",
    icp.REASON_EMPLOYEE_COUNT_UNKNOWN: "Employee count not known",
    icp.REASON_INDUSTRY_NOT_TARGETED: "Industry is not targeted by this campaign",
    icp.REASON_INDUSTRY_UNKNOWN: "Industry not known",
    icp.REASON_INDUSTRY_UNCONFIRMED: "Industry may be outside the targeted industries and needs a check",
    icp.REASON_INDUSTRY_WEAK: "Industry rests on weak evidence",
    icp.REASON_INDUSTRY_CONFLICT: "Sources disagree about the industry",
    icp.REASON_OUTSIDE_RADIUS: "All known sites are outside the campaign radius",
    icp.REASON_LOCATION_UNVERIFIED: "No verified site position inside the campaign radius",
    icp.REASON_SITE_ADDRESS_UNVERIFIED: "A site is inside the campaign area, but its street address is not verified",
    icp.REASON_ONSITE_HEADCOUNT_UNVERIFIED: "An employee count is published, but it is not confirmed for a site inside the radius",
    icp.REASON_ESTIMATE_UNSUPPORTED: "A site headcount is recorded, but its source, estimation method or confidence is missing",
    icp.REASON_HEADCOUNT_CONFLICT: "Published employee counts contradict each other",
    icp.REASON_IDENTITY_UNCONFIRMED: "Identity not confirmed by a second source or the imprint",
    icp.REASON_EMPLOYEE_COUNT_BELOW_MINIMUM: "Employee count is below the campaign minimum",
}
GATE_LABELS: dict[str, str] = {
    ICP_MATCHED: "Matched",
    ICP_FAILED: "Not a fit",
    ICP_NEEDS_VERIFICATION: "Needs verification",
}
DISCOVERY_EXCLUDED = "excluded"


@dataclass(frozen=True)
class QualificationEvaluation:
    stage: PipelineStage
    has_evidence: bool
    icp_gate: str
    decision_maker_gate: str
    interest_gate: str
    reason: str | None
    reasons: tuple[str, ...] = ()
    employee_count: int | None = None
    icp_matched: bool = False
    has_named_buyer: bool = False
    has_genuine_interest: bool = False
    geography: str = icp.GEO_UNVERIFIED
    exclusion_reason: str | None = None
    # The three states of the ICP criteria. An exclusion does not hide what the evidence itself says.
    confirmed: tuple[str, ...] = ()
    incomplete: tuple[str, ...] = ()
    negative: tuple[str, ...] = ()
    site_counts: tuple[headcount.SiteCount, ...] = ()
    used_site_count: headcount.SiteCount | None = None

    @property
    def is_excluded(self) -> bool:
        return REASON_EXCLUDED_BY_DISCOVERY in self.reasons

    @property
    def icp_label(self) -> str:
        return GATE_LABELS[self.icp_gate]

    @property
    def reason_labels(self) -> list[str]:
        labels = [REASON_LABELS[r] for r in self.reasons]
        if self.is_excluded and self.exclusion_reason:
            labels[0] = f"{labels[0]}: {self.exclusion_reason}"
        return labels

    @property
    def confirmed_labels(self) -> list[str]:
        used = self.used_site_count
        return [icp.CRITERION_LABELS[c] + (f" ({used.count}, {used.quality_label})" if c == icp.HEADCOUNT and used else "")
                for c in self.confirmed]

    @property
    def incomplete_labels(self) -> list[str]:
        return [REASON_LABELS[r] for r in self.incomplete]

    @property
    def negative_labels(self) -> list[str]:
        return [REASON_LABELS[r] for r in self.negative]

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage.value,
            "has_evidence": self.has_evidence,
            "icp_gate": self.icp_gate,
            "decision_maker_gate": self.decision_maker_gate,
            "interest_gate": self.interest_gate,
            "reason": self.reason,
            "reasons": list(self.reasons),
            "employee_count": self.employee_count,
            "icp_matched": self.icp_matched,
            "has_named_buyer": self.has_named_buyer,
            "has_genuine_interest": self.has_genuine_interest,
            "geography": self.geography,
            "is_excluded": self.is_excluded,
            "exclusion_reason": self.exclusion_reason,
            "icp_label": self.icp_label,
            "reason_labels": self.reason_labels,
            "confirmed": list(self.confirmed),
            "incomplete": list(self.incomplete),
            "negative": list(self.negative),
            "confirmed_labels": self.confirmed_labels,
            "incomplete_labels": self.incomplete_labels,
            "negative_labels": self.negative_labels,
            "site_headcounts": [c.as_dict() for c in self.site_counts],
            "site_headcount_quality": self.used_site_count.quality if self.used_site_count else None,
            "site_headcount_quality_label": self.used_site_count.quality_label if self.used_site_count else None,
        }


def _has_real_evidence(session: Session, company_id: int) -> bool:
    evidence_id = session.scalar(
        select(ResearchEvidence.id)
        .where(
            ResearchEvidence.company_id == company_id,
            ResearchEvidence.verification_status != VerificationStatus.SIMULATED,
            ResearchEvidence.extraction_method != ExtractionMethod.SIMULATION,
        )
        .limit(1)
    )
    return evidence_id is not None


def _has_named_buyer(session: Session, company_id: int) -> bool:
    buyer_id = session.scalar(
        select(DecisionMaker.id)
        .where(
            DecisionMaker.company_id == company_id,
            DecisionMaker.is_purchasing_decision_maker.is_(True),
            func.trim(DecisionMaker.full_name) != "",
        )
        .limit(1)
    )
    return buyer_id is not None


def _not_withdrawn():
    """No genuine refusal was recorded after this activity."""
    later = aliased(CrmActivity)
    return ~exists(
        select(later.id).where(
            later.company_id == CrmActivity.company_id,
            later.activity_type == INTEREST_WITHDRAWN_ACTIVITY_TYPE,
            later.is_simulated.is_(False),
            later.id > CrmActivity.id,
        )
    )


def _has_genuine_interest(session: Session, company: Company) -> bool:
    if company.is_simulated:
        return False
    activity_id = session.scalar(
        select(CrmActivity.id)
        .where(
            CrmActivity.company_id == company.id,
            CrmActivity.activity_type == INTEREST_ACTIVITY_TYPE,
            CrmActivity.is_simulated.is_(False),
            _not_withdrawn(),
        )
        .limit(1)
    )
    if activity_id is not None:
        return True
    session_id = session.scalar(
        select(VoiceCallSession.id)
        .where(
            VoiceCallSession.company_id == company.id,
            VoiceCallSession.outcome == VoiceCallOutcome.INTERESTED,
            VoiceCallSession.is_simulated.is_(False),
        )
        .limit(1)
    )
    return session_id is not None


def _gate(company: Company, result: icp.IcpEvaluation) -> tuple[str, tuple[str, ...]]:
    """(gate, reasons). Contradicting evidence wins over open checks and is listed alone."""
    if company.discovery_status == DISCOVERY_EXCLUDED:
        return ICP_FAILED, (REASON_EXCLUDED_BY_DISCOVERY,)
    if result.negative:
        if company.restored_manually:
            # A person overruled the rejection. The evidence against the company stays listed as open.
            return ICP_NEEDS_VERIFICATION, result.negative_reasons + result.incomplete_reasons
        return ICP_FAILED, result.negative_reasons
    if result.incomplete:
        return ICP_NEEDS_VERIFICATION, result.incomplete_reasons
    return ICP_MATCHED, ()


def evaluate_company(
    session: Session, company: Company, campaign: Campaign, *,
    result: icp.IcpEvaluation | None = None,
) -> QualificationEvaluation:
    """Gates and stage from the stored evidence. Pass `result` when the ICP was evaluated a moment ago."""
    if result is None:
        result = icp.evaluate_stored(session, company, icp.criteria_lookup(session)(company))
    has_evidence = _has_real_evidence(session, company.id)
    icp_gate, reasons = _gate(company, result)
    has_named_buyer = _has_named_buyer(session, company.id)
    has_genuine_interest = _has_genuine_interest(session, company)

    if company.discovery_status == DISCOVERY_EXCLUDED:
        # Exclusion is a discovery decision, not a sales stage: a restored record resumes from the start.
        stage = PipelineStage.DISCOVERED
    elif not has_evidence:
        stage = PipelineStage.DISCOVERED
        reasons = (REASON_NO_EVIDENCE,)
    elif icp_gate == ICP_FAILED:
        stage = PipelineStage.DISQUALIFIED
    elif icp_gate == ICP_NEEDS_VERIFICATION:
        # Enriched means that research found something beyond the directory listing. It is progress, not a match.
        stage = PipelineStage.ENRICHED if result.has_research else PipelineStage.DISCOVERED
    elif has_named_buyer and has_genuine_interest:
        stage = PipelineStage.QUALIFIED
    elif has_named_buyer:
        stage = PipelineStage.OUTREACH_READY
    elif has_genuine_interest:
        stage = PipelineStage.INTERESTED
    else:
        stage = PipelineStage.ICP_MATCHED

    return QualificationEvaluation(
        stage=stage,
        has_evidence=has_evidence,
        icp_gate=icp_gate,
        decision_maker_gate=GATE_MATCHED if has_named_buyer else GATE_NOT_MATCHED,
        interest_gate=GATE_CONFIRMED if has_genuine_interest else GATE_NONE,
        reason=reasons[0] if reasons else None,
        reasons=reasons,
        employee_count=result.employee_count,
        icp_matched=icp_gate == ICP_MATCHED,
        has_named_buyer=has_named_buyer,
        has_genuine_interest=has_genuine_interest,
        geography=result.geography,
        exclusion_reason=company.exclusion_reason if company.discovery_status == DISCOVERY_EXCLUDED else None,
        confirmed=result.confirmed,
        incomplete=result.incomplete_reasons,
        negative=result.negative_reasons,
        site_counts=result.site_counts,
        used_site_count=result.used_site_count,
    )


def apply_qualification(
    session: Session, company: Company, campaign: Campaign, *,
    result: icp.IcpEvaluation | None = None,
) -> QualificationEvaluation:
    previous_stage = PipelineStage(company.pipeline_stage)
    evaluation = evaluate_company(session, company, campaign, result=result)

    company.pipeline_stage = evaluation.stage
    if evaluation.stage == PipelineStage.QUALIFIED and company.qualified_at is None:
        company.qualified_at = utc_now()

    if evaluation.stage != previous_stage:
        description_parts = [
            f"icp={evaluation.icp_gate}",
            f"decision_maker={evaluation.decision_maker_gate}",
            f"interest={evaluation.interest_gate}",
        ]
        if evaluation.reasons:
            description_parts.append("reasons=" + ",".join(evaluation.reasons))
        activity = CrmActivity(
            company_id=company.id,
            campaign_id=campaign.id,
            activity_type=STAGE_CHANGE_ACTIVITY_TYPE,
            title=(
                f"Stage changed from {previous_stage.value} to {evaluation.stage.value}"
            ),
            description="; ".join(description_parts),
            occurred_at=utc_now(),
            is_simulated=company.is_simulated,
        )
        session.add(activity)

    session.flush()
    return evaluation


def _real_interest_clause():
    return or_(
        exists(
            select(CrmActivity.id).where(
                CrmActivity.company_id == Company.id,
                CrmActivity.activity_type == INTEREST_ACTIVITY_TYPE,
                CrmActivity.is_simulated.is_(False),
                _not_withdrawn(),
            )
        ),
        exists(
            select(VoiceCallSession.id).where(
                VoiceCallSession.company_id == Company.id,
                VoiceCallSession.outcome == VoiceCallOutcome.INTERESTED,
                VoiceCallSession.is_simulated.is_(False),
            )
        ),
    )


def count_real_qualified_leads(session: Session, campaign_id: int) -> int:
    statement = (
        select(func.count())
        .select_from(Company)
        .where(
            Company.campaign_id == campaign_id,
            Company.pipeline_stage == PipelineStage.QUALIFIED,
            Company.is_simulated.is_(False),
            _real_interest_clause(),
        )
    )
    return int(session.scalar(statement) or 0)
