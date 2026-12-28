"""The single place that decides verification, discovery status and research status of a discovered company.

It also moves the pipeline stage, from the same evaluation of the same evidence (app.discovery.icp), so status and
stage always change together.
"""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.db.models import Company
from app.db.models.enums import VerificationStatus
from app.discovery import food, headcount, icp, verdicts
from app.discovery.config import DiscoveryConfig, load_discovery_config
from app.discovery.employees import SCOPE_LABELS
from app.modules.qualification.service import QualificationEvaluation, apply_qualification

# Exclusions that follow from the campaign criteria. They are judged again on every evaluation; a classification
# exclusion stays until a record is judged active or the company is restored by hand.
CRITERIA_CATEGORIES = {"below_minimum", "industry_not_selected"}
RESTORED = "Restored manually"
_MATCH, _REVIEW, _CANDIDATE = "Location-specific employee count ", "Needs verification: ", "Candidate: "
_RESTORE_NOTE = re.compile(rf"^{RESTORED}.*?\.(?= (?:{_MATCH}|{_REVIEW}|{_CANDIDATE})|$)", re.DOTALL)


def restore_note(note: str = "") -> str:
    """The sentence that records a manual restore, optionally with the person's own words."""
    words = " ".join(note.split())[:200].rstrip(" .")
    return f"{RESTORED}: {words}." if words else f"{RESTORED}."


def refresh_company_status(
    session: Session, company: Company, cfg: DiscoveryConfig | None = None, criteria: icp.IcpCriteria | None = None,
) -> QualificationEvaluation:
    """Evaluate the stored evidence once and set discovery status and pipeline stage from it.

    Pass `criteria` when many companies of one campaign are evaluated in a row.
    """
    cfg = cfg or load_discovery_config()
    criteria = criteria or icp.criteria_lookup(session, cfg)(company)
    evidence = icp.evidence_of(session, company.id)
    result = icp.evaluate(company, evidence, criteria)
    if company.discovery_status is not None:
        _set_status(session, company, cfg, criteria, result, listed=any(e.field_name.startswith("discovery:") for e in evidence))
    return apply_qualification(session, company, company.campaign, result=result)


def _set_status(
    session: Session, company: Company, cfg: DiscoveryConfig, criteria: icp.IcpCriteria, result: icp.IcpEvaluation, *, listed: bool,
) -> None:
    """Order of precedence: manual restore, classification exclusion, headcount below the minimum, industry outside
    the selection, ICP match, needs review, otherwise a plain candidate."""
    if result.identity_confirmed:
        company.verification_status = VerificationStatus.VERIFIED
    else:
        company.verification_status = VerificationStatus.INFERRED if listed else VerificationStatus.UNKNOWN
    company.research_status = "basic_profile" if result.counts["location"] else "needs_enrichment"

    # A manual restore is a human decision and is never overridden automatically.
    if not company.restored_manually:
        known, exclusion = verdicts.exclusion_of(session, company.id)
        if exclusion is not None:
            reason, category = exclusion
            _exclude(company, category, reason)
            return
        if (not known and company.discovery_status == "excluded" and company.exclusion_category
                and company.exclusion_category not in CRITERIA_CATEGORIES):
            company.research_status = "excluded"
            return
        if icp.HEADCOUNT in result.negative:
            _exclude(company, "below_minimum", _below_minimum(result, criteria.discovery_minimum))
            return
        if icp.INDUSTRY in result.negative:
            group = cfg.group_of_industry(company.industry)
            label = cfg.group(group).label if group else company.industry
            _exclude(company, "industry_not_selected", f"Industry '{label}' is outside the selected industry groups")
            return

    company.exclusion_category = company.exclusion_reason = None
    company.discovery_status, reason = _active_status(company, criteria, result)
    if company.restored_manually:
        kept = _RESTORE_NOTE.match(company.status_reason or "")
        reason = f"{kept.group() if kept else restore_note()} {reason}"
    company.status_reason = reason[:400]


def _active_status(company: Company, criteria: icp.IcpCriteria, result: icp.IcpEvaluation) -> tuple[str, str]:
    """(discovery status, reason) of a company that is not excluded."""
    if result.matched:
        return "icp_match", (
            f"{_MATCH}{result.site_employee_count}, {result.used_site_count.quality_label} (minimum {criteria.discovery_minimum}); identity confirmed; "
            f"industry {company.industry} ({company.industry_confidence} confidence); verified site"
        )
    reasons, needs_review = _open_points(company, criteria, result)
    if needs_review:
        return "needs_review", _REVIEW + "; ".join(reasons)
    return "new", _CANDIDATE + ("; ".join(reasons) or "on-site headcount not yet researched")


def _exclude(company: Company, category: str, reason: str) -> None:
    company.discovery_status = company.research_status = "excluded"
    company.exclusion_category, company.exclusion_reason = category, reason[:200]
    company.status_reason = reason[:400]


def _below_minimum(result: icp.IcpEvaluation, minimum: int) -> str:
    scope, count = result.upper_bound if result.upper_bound and result.upper_bound[1] < minimum else (
        "location", result.site_employee_count)
    return f"Published {SCOPE_LABELS[scope].lower()} employee count ({count}) is below the minimum ({minimum})"


def _open_points(company: Company, criteria: icp.IcpCriteria, result: icp.IcpEvaluation) -> tuple[list[str], bool]:
    """(what is still open, in words; whether a person should look at it now rather than after more research)."""
    codes = set(result.incomplete_reasons) | set(result.negative_reasons)
    minimum = criteria.discovery_minimum
    reasons: list[str] = []
    industry_open = True
    if icp.REASON_INDUSTRY_CONFLICT in codes:
        reasons.append("industry evidence conflicts")
    elif icp.REASON_INDUSTRY_UNKNOWN in codes:
        reasons.append("industry unknown")
    else:
        if company.industry_confidence not in ("medium", "high"):
            reasons.append("industry confidence is low")
        off_target = bool(codes & {icp.REASON_INDUSTRY_UNCONFIRMED, icp.REASON_INDUSTRY_NOT_TARGETED})
        # Searched for on purpose, but not in the campaign's own target list: open, though nothing to review yet.
        searched = criteria.selected is not None and company.industry in criteria.selected
        # A food company whose evidence shows neither production nor food technology: a person has to decide.
        undecided_food = company.industry == food.SECTOR and not company.industry_manual
        industry_open = off_target and (undecided_food or not searched)
        if undecided_food:
            reasons.append("food company: the evidence shows neither production nor food technology")
        elif off_target and not result.corporate_venue:
            reasons.append("industry is not one of the campaign's target industries" if searched
                           else "industry may be outside the selected groups")
    if result.count_conflict:
        reasons.append(result.count_conflict)
    if result.corporate_venue:
        reasons.append("corporate entity of a hospitality/retail operator: verify this is a corporate office, not a venue")
    has_coordinates = any(loc.latitude is not None for loc in company.locations)
    if icp.REASON_OUTSIDE_RADIUS in codes:
        reasons.append("all known sites are outside the campaign radius")
    elif not has_coordinates:
        reasons.append("no coordinates")
    elif icp.LOCATION in result.incomplete:
        reasons.append("coordinates available, address unverified")
    if icp.REASON_EMPLOYEE_COUNT_BELOW_MINIMUM in codes:
        note = _below_minimum(result, minimum)
        reasons.append(note[0].lower() + note[1:])
    larger = next(((s, max(result.counts[s])) for s in ("germany", "regional", "global", "unspecified")
                   if result.counts[s] and max(result.counts[s]) >= minimum), None)
    site_known = result.site_employee_count is not None
    if not site_known and larger is not None:
        reasons.append(f"{SCOPE_LABELS[larger[0]].lower()} count {larger[1]} does not confirm the on-site headcount")
    unassigned = not site_known and bool(result.counts["location"])
    if unassigned:
        reasons.append("a site headcount is published, but not for a verified site inside the radius")
    if result.used_site_count is not None:
        reasons.append(f"site headcount {result.site_employee_count} is {result.used_site_count.quality_label}")
    unsupported = next((c for c in result.site_counts if c.quality == headcount.INCOMPLETE), None)
    if unsupported and not site_known:
        reasons.append(f"site headcount {unsupported.count} is an {unsupported.quality_label}")
    large_site = site_known and result.site_employee_count >= minimum
    if large_site and not result.identity_confirmed:
        reasons.append("identity not confirmed by a second source or the imprint")
    needs_review = (industry_open or bool(result.count_conflict) or result.corporate_venue or not has_coordinates
                    or bool(result.negative) or (larger is not None and not site_known) or unassigned or large_site
                    or (unsupported is not None and not site_known))
    return reasons, needs_review
