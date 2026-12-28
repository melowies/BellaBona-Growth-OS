"""The single source of truth for every discovery number shown anywhere in the application.

The Overview dashboard, the Discover page, the company table, run history and the CSV export all read from
here, so one metric has exactly one definition:

Records (per run, from the run's record funnel)
  raw              records returned by providers (a company can appear in several providers)
  out_of_radius    records located outside the search radius (or without any usable location)
  dropped_invalid  records without a usable name
  discarded        records that are not companies (e.g. bare buildings) and were not stored
  duplicates       records merged into another record of the same source batch
  groups           distinct company visits after merging  (= inserted + updated + revisits + deferred)
Companies (cumulative, per campaign, from the database)
  total            every company stored for the campaign, including excluded ones (kept for review)
  active           total - excluded: the candidates that need research
  excluded         stored but out of scope, each with a human-readable reason; restorable manually
  confirmed_icp    active companies whose location-specific employee count AND location AND industry are confirmed
  qualified        active companies that reached the qualified pipeline stage (set by later phases only)
Per-run ledger (discovery_run_companies)
  inserted         companies this run created
  updated          companies that already existed and were touched/extended by this run

Provider statistics are always labelled per provider and never presented as campaign totals.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Campaign, Company, CompanyLocation, ResearchEvidence
from app.db.models.discovery import DiscoveryRun, DiscoveryRunCompany
from app.db.models.enums import PipelineStage
from app.discovery.config import DiscoveryConfig
from app.discovery.employees import is_employee_field

VERIFIED_SITE = ("confirmed", "address_match")
FUNNEL_KEYS = ("raw", "out_of_radius", "dropped_invalid", "discarded", "excluded_records", "kept", "duplicates", "groups", "deferred")
DISCOVERED = Company.discovery_status.is_not(None)
ACTIVE = (Company.discovery_status.is_not(None)) & (Company.discovery_status != "excluded")


def _count(session: Session, *conditions) -> int:
    return int(session.scalar(select(func.count(Company.id)).where(*conditions)) or 0)


def campaign_stats(session: Session, campaign_id: int, cfg: DiscoveryConfig | None = None) -> dict[str, Any]:
    """Cumulative campaign statistics. Every figure is a count of companies unless stated otherwise."""
    campaign = session.get(Campaign, campaign_id)
    base = (Company.campaign_id == campaign_id, Company.is_simulated.is_(False))
    total = _count(session, *base, DISCOVERED)
    excluded = _count(session, *base, Company.discovery_status == "excluded")
    active = total - excluded
    by_status = {
        status: _count(session, *base, Company.discovery_status == status)
        for status in ("new", "needs_review", "icp_match")
    }
    needs_enrichment = _count(session, *base, ACTIVE, Company.research_status == "needs_enrichment")
    basic_profile = _count(session, *base, ACTIVE, Company.research_status == "basic_profile")
    qualified = _count(session, *base, ACTIVE, Company.pipeline_stage == PipelineStage.QUALIFIED)

    def active_with(*extra) -> int:
        return _count(session, *base, ACTIVE, *extra)

    with_website = active_with(Company.website.is_not(None))
    verified_loc_ids = select(CompanyLocation.company_id).where(CompanyLocation.location_confidence.in_(VERIFIED_SITE))
    coords_ids = select(CompanyLocation.company_id).where(CompanyLocation.latitude.is_not(None))
    with_coordinates = active_with(Company.id.in_(coords_ids))
    with_verified_location = active_with(Company.id.in_(verified_loc_ids))
    complete_address = active_with(
        Company.street.is_not(None), Company.postal_code.is_not(None), Company.city != "Unknown"
    )
    # Any employee evidence at all, split by what the evidence actually describes.
    emp_rows = session.execute(
        select(ResearchEvidence.field_name, func.count(func.distinct(ResearchEvidence.company_id)))
        .join(Company, Company.id == ResearchEvidence.company_id)
        .where(*base, ACTIVE, ResearchEvidence.field_name.like("employees%"))
        .group_by(ResearchEvidence.field_name)
    ).all()
    employee_scopes = {}
    for name, n in emp_rows:
        if is_employee_field(name):
            scope = name.split(":", 1)[1] if ":" in name else "unspecified"
            employee_scopes[scope] = employee_scopes.get(scope, 0) + int(n)
    with_employee_info = active_with(Company.employee_info.is_not(None))
    unknown_industry = active_with(Company.industry.in_(("unknown", "")))
    industries = dict(
        session.execute(
            select(Company.industry, func.count(Company.id)).where(*base, ACTIVE).group_by(Company.industry)
        ).all()
    )
    categories = dict(
        session.execute(
            select(Company.exclusion_category, func.count(Company.id))
            .where(*base, Company.discovery_status == "excluded").group_by(Company.exclusion_category)
        ).all()
    )
    source_rows = session.execute(
        select(ResearchEvidence.field_name, func.count(func.distinct(ResearchEvidence.company_id)))
        .join(Company, Company.id == ResearchEvidence.company_id)
        .where(*base, ACTIVE, ResearchEvidence.field_name.like("discovery:%"))
        .group_by(ResearchEvidence.field_name)
    ).all()
    by_source = {name.split(":", 1)[1]: int(n) for name, n in source_rows}

    runs = list(session.scalars(select(DiscoveryRun).where(DiscoveryRun.campaign_id == campaign_id).order_by(DiscoveryRun.id)))
    latest = runs[-1] if runs else None
    criteria = (latest.criteria if latest else None) or {}
    discovery_target = int(criteria.get("target") or 0)
    qualified_target = int(campaign.target_qualified_leads) if campaign else 0
    ledger_inserted = int(
        session.scalar(
            select(func.count(DiscoveryRunCompany.id)).join(DiscoveryRun, DiscoveryRun.id == DiscoveryRunCompany.run_id)
            .where(DiscoveryRun.campaign_id == campaign_id, DiscoveryRunCompany.outcome == "inserted")
        ) or 0
    )
    deferred = sum(int((r.counters or {}).get("deferred", 0)) for r in runs[-1:])  # latest run only: older runs are superseded
    providers = _provider_overview(runs[-1:] and runs[-1] or None)
    incomplete = [k for k, v in providers.items() if v["status"] in {"failed", "partial", "cancelled"}]
    disabled = [k for k, v in providers.items() if v["status"] == "disabled"]
    stats = {
        "campaign_id": campaign_id,
        "records": {
            "companies_total": total,
            "active": active,
            "excluded": excluded,
            "by_status": by_status,
        },
        "discovery": {
            "candidates": active,
            "needs_research": needs_enrichment,
            "basic_profile": basic_profile,
            "with_website": with_website,
            "with_complete_address": complete_address,
            "with_coordinates": with_coordinates,
            "with_verified_location": with_verified_location,
            "with_employee_info": with_employee_info,
            "employee_evidence_by_scope": employee_scopes,
            "unknown_industry": unknown_industry,
            "industries": industries,
            "by_source": by_source,
            "deferred": deferred,
            "target": discovery_target,
        },
        "icp": {"confirmed": by_status["icp_match"], "needs_verification": by_status["needs_review"], "target": discovery_target},
        "qualified": {"count": qualified, "target": qualified_target},
        "excluded_by_category": {(k or "other"): int(v) for k, v in categories.items()},
        "providers": providers,
        "search_complete": bool(latest and latest.sources_exhausted and not incomplete and not deferred),
        "incomplete_sources": incomplete,
        "disabled_sources": disabled,
        "runs": len(runs),
        "latest_run_id": latest.id if latest else None,
    }
    stats["checks"] = _campaign_checks(stats, ledger_inserted, runs)
    return stats


def _provider_overview(run: DiscoveryRun | None) -> dict[str, dict[str, Any]]:
    """Provider health of the latest run. These numbers describe ONE provider in ONE run, never the campaign."""
    out: dict[str, dict[str, Any]] = {}
    if run is None:
        return out
    for key, st in (run.providers or {}).items():
        funnel = st.get("funnel") or {}
        out[key] = {
            "label": st.get("label", key),
            "status": st.get("status", "pending"),
            "error": st.get("error"),
            "reason": st.get("reason"),
            "raw_records": int(funnel.get("raw", st.get("raw", 0)) or 0),
            "deferred": int(funnel.get("deferred", 0) or 0),
            "requests": int(st.get("requests", 0) or 0),
            "cache_hits": int(st.get("cache_hits", 0) or 0),
            "retries": int(st.get("retries", 0) or 0),
            "failed_requests": int(st.get("failed_requests", 0) or 0),
            "scope": "this provider, latest run",
        }
    return out


def _campaign_checks(stats: dict[str, Any], ledger_inserted: int, runs: list[DiscoveryRun]) -> list[dict[str, Any]]:
    rec = stats["records"]
    checks = [
        _check("active + excluded = total", rec["active"] + rec["excluded"], rec["companies_total"]),
        _check("status buckets = active", sum(rec["by_status"].values()), rec["active"]),
        _check("ICP confirmed + needs verification <= active", stats["icp"]["confirmed"] + stats["icp"]["needs_verification"], None, upper=rec["active"]),
        _check("qualified <= confirmed ICP is not required, qualified <= active", stats["qualified"]["count"], None, upper=rec["active"]),
    ]
    if runs:
        checks.append(_check("companies in total = sum of per-run inserted (ledger)", rec["companies_total"], ledger_inserted))
    return checks


def _check(name: str, left: int, right: int | None, *, upper: int | None = None) -> dict[str, Any]:
    ok = left <= upper if upper is not None else left == right
    return {"name": name, "left": left, "right": upper if upper is not None else right, "ok": bool(ok)}


# ===================================================================================== run
def run_stats(session: Session, run: DiscoveryRun) -> dict[str, Any]:
    """Per-run statistics: record funnel, company outcomes (ledger), provider contributions."""
    counters = dict(run.counters or {})
    ledger = dict(
        session.execute(
            select(DiscoveryRunCompany.outcome, func.count(DiscoveryRunCompany.id))
            .where(DiscoveryRunCompany.run_id == run.id).group_by(DiscoveryRunCompany.outcome)
        ).all()
    )
    inserted, updated = int(ledger.get("inserted", 0)), int(ledger.get("updated", 0))
    # Of the companies this run touched, how many are currently active vs excluded.
    status_rows = dict(
        session.execute(
            select(Company.discovery_status, func.count(Company.id))
            .join(DiscoveryRunCompany, DiscoveryRunCompany.company_id == Company.id)
            .where(DiscoveryRunCompany.run_id == run.id).group_by(Company.discovery_status)
        ).all()
    )
    touched_excluded = int(status_rows.get("excluded", 0))
    touched = inserted + updated
    funnel = {k: int(counters.get(k, 0)) for k in FUNNEL_KEYS}
    revisits = int(counters.get("revisits", 0))
    providers = {}
    for key, st in (run.providers or {}).items():
        f = st.get("funnel") or {}
        providers[key] = {
            "label": st.get("label", key), "status": st.get("status"),
            "funnel": {k: int(f.get(k, 0)) for k in FUNNEL_KEYS} if f else None,
            "scope": "this provider only",
        }
    legacy = "groups" not in counters
    checks = [] if legacy else [
        _check(
            "raw = out of radius + invalid + discarded + duplicates + groups",
            funnel["raw"],
            funnel["out_of_radius"] + funnel["dropped_invalid"] + funnel["discarded"] + funnel["duplicates"] + funnel["groups"],
        ),
        _check("groups = inserted + updated + revisits + deferred", funnel["groups"], touched + revisits + funnel["deferred"]),
    ]
    if not legacy and run.status in {"completed", "completed_with_errors", "failed", "cancelled", "interrupted"} and funnel["raw"]:
        checks.append(_check("run counters = ledger", int(counters.get("inserted", 0)) + int(counters.get("updated", 0)), touched))
    return {
        "run_id": run.id,
        "legacy": legacy,
        "records": {**funnel, "irrelevant_records": funnel["discarded"] + funnel["excluded_records"]},
        "companies": {
            "touched": touched, "inserted": inserted, "updated": updated, "revisits": revisits,
            "deferred": funnel["deferred"], "active_now": touched - touched_excluded, "excluded_now": touched_excluded,
        },
        "providers": providers,
        "checks": checks,
    }


def reconciliation_ok(stats: dict[str, Any]) -> bool:
    return all(c["ok"] for c in stats.get("checks", []))


def counter_summary(counter: Counter) -> dict[str, int]:
    return dict(counter)
