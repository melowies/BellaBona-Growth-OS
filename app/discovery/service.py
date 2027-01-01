"""Read/write service for discovery: campaigns per city, runs, company views and CSV export."""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config_loader import AppConfig
from app.core.errors import NotFoundError
from app.db.base import utc_now
from app.db.models import Campaign, Company, ResearchEvidence
from app.db.models.discovery import DiscoveryEvent, DiscoveryRun
from app.db.models.enums import CampaignStatus, PipelineStage
from app.discovery import headcount, icp, verdicts
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import ResolvedCity
from app.discovery.normalize import has_complete_address
from app.discovery.employees import SCOPE_LABELS, field_name as employee_field, is_employee_field, scope_of_field
from app.discovery.pipeline import CONFIDENCE_RANK, Criteria
from app.discovery.snapshot import cached
from app.discovery.stats import campaign_stats, run_stats
from app.discovery.status import refresh_company_status, restore_note
from app.modules.qualification.service import REASON_LABELS, evaluate_company

STATUS_LABELS = {"new": "New", "needs_review": "Needs review", "icp_match": "ICP match", "excluded": "Excluded"}
RESEARCH_LABELS = {"needs_enrichment": "Needs enrichment", "basic_profile": "Basic profile", "excluded": "Excluded"}
SOURCE_LABELS = {"overpass": "OpenStreetMap", "wikidata": "Wikidata", "website": "Official website"}
LOCATION_LABELS = {
    "confirmed": "Address confirmed on the company website",
    "address_match": "Street address published by the source",
    "coordinates_only": "Coordinates available, address unverified",
    "approximate": "Approximate position (place centre), not the company site",
    "none": "No location",
}
CATEGORY_LABELS = {}
FIELD_LABELS = {
    "website": "Website", "address": "Street address", "coordinates": "Coordinates", "industry": "Industry",
    "employees": "Employee count", "legal_name": "Legal name",
}


# ================================================================= campaigns and runs
def ensure_campaign_for_city(
    session: Session, config: AppConfig, discovery_cfg: DiscoveryConfig, city: ResolvedCity, criteria: Criteria
) -> Campaign:
    """Select the campaign for a city, creating an independent one when none exists. Never touches another city's data."""
    existing = session.scalar(select(Campaign).where(Campaign.city == city.key).order_by(Campaign.is_default.desc(), Campaign.id))
    if existing is not None:
        return existing
    defaults = config.campaign_defaults
    name = defaults.default_name_template.format(city=city.name)
    if session.scalar(select(Campaign.id).where(Campaign.name == name)) is not None:
        name = f"{name} ({city.key})"
    started = utc_now()
    industries = sorted(discovery_cfg.industries_for_groups(criteria.industries)) or list(defaults.target_industries)
    campaign = Campaign(
        name=name, city=city.key, country=city.country, radius_km=int(criteria.radius_km),
        min_employees=criteria.min_employees, target_qualified_leads=defaults.target_qualified_leads,
        duration_days=defaults.duration_days, meal_price_min_eur=defaults.meal_price_min_eur,
        meal_price_max_eur=defaults.meal_price_max_eur, weekly_menu_dishes=defaults.weekly_menu_dishes,
        target_industries=industries, persona_keys=list(defaults.persona_keys), status=CampaignStatus.ACTIVE,
        is_default=False, started_at=started, ends_at=started + timedelta(days=defaults.duration_days),
        config_snapshot={
            "campaign_defaults": defaults.model_dump(), "offer": config.offer.model_dump(),
            "city": {"key": city.key, "name": city.name, "latitude": city.latitude, "longitude": city.longitude,
                     "source": city.source},
            "created_by": "discovery",
        },
    )
    session.add(campaign)
    session.flush()
    return campaign


def create_run(
    session: Session, campaign: Campaign, city: ResolvedCity, criteria: Criteria, *, rerun_of_id: int | None = None
) -> DiscoveryRun:
    run = DiscoveryRun(
        campaign_id=campaign.id, city_key=city.key, city_name=city.name, center_lat=city.latitude,
        center_lon=city.longitude, criteria=criteria.as_dict(), status="queued", counters={}, providers={},
        rerun_of_id=rerun_of_id, is_simulated=False,
    )
    session.add(run)
    session.flush()
    return run


def get_run(session: Session, run_id: int) -> DiscoveryRun:
    run = session.get(DiscoveryRun, run_id)
    if run is None:
        raise NotFoundError(f"Discovery run {run_id} not found")
    return run


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _live_elapsed(run: DiscoveryRun) -> float:
    """Stored elapsed time plus the time since the last progress write while the run is actively working."""
    base = float(run.elapsed_seconds or 0.0)
    if run.status in {"running", "pausing", "cancelling"} and run.updated_at is not None:
        return base + max(0.0, (utc_now() - run.updated_at).total_seconds())
    return base


def run_to_dict(run: DiscoveryRun, *, live_elapsed: float | None = None) -> dict[str, Any]:
    counters = dict(run.counters or {})
    counters.pop("failed_requests_base", None)
    criteria = run.criteria or {}
    target = int(criteria.get("target") or 0)
    touched = int(counters.get("inserted", 0)) + int(counters.get("updated", 0))
    return {
        "id": run.id,
        "campaign_id": run.campaign_id,
        "city_key": run.city_key,
        "city_name": run.city_name,
        "center": {"lat": run.center_lat, "lon": run.center_lon},
        "criteria": criteria,
        "status": run.status,
        "phase": run.phase,
        "current_provider": run.current_provider,
        "counters": counters,
        "providers": run.providers or {},
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
        "created_at": _iso(run.created_at),
        "elapsed_seconds": round(live_elapsed if live_elapsed is not None else _live_elapsed(run), 1),
        "target": target,
        "target_reached": bool(run.target_reached),
        "sources_exhausted": bool(run.sources_exhausted),
        "progress_percent": round(min(touched / target, 1.0) * 100) if target else 0,
        "error_summary": run.error_summary,
        "rerun_of_id": run.rerun_of_id,
        "is_active": run.status in {"queued", "running", "pausing", "paused", "cancelling"},
    }


def events_after(session: Session, run_id: int, after_seq: int = 0, limit: int = 300) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(DiscoveryEvent).where(DiscoveryEvent.run_id == run_id, DiscoveryEvent.seq > after_seq)
        .order_by(DiscoveryEvent.seq).limit(limit)
    )
    return [
        {"seq": e.seq, "at": _iso(e.at), "level": e.level, "phase": e.phase, "provider": e.provider,
         "message": e.message, "data": e.data}
        for e in rows
    ]


def list_runs(session: Session, *, campaign_id: int | None = None, limit: int = 100) -> list[DiscoveryRun]:
    stmt = select(DiscoveryRun).order_by(DiscoveryRun.id.desc()).limit(limit)
    if campaign_id is not None:
        stmt = stmt.where(DiscoveryRun.campaign_id == campaign_id)
    return list(session.scalars(stmt))


def latest_run(session: Session, campaign_id: int) -> DiscoveryRun | None:
    return session.scalar(
        select(DiscoveryRun).where(DiscoveryRun.campaign_id == campaign_id).order_by(DiscoveryRun.id.desc()).limit(1)
    )


# ===================================================================== company views
def _address_complete(company: Company) -> bool:
    if has_complete_address(company.street, company.postal_code, company.city if company.city != "Unknown" else None):
        return True
    return any(has_complete_address(l.street, l.postal_code, l.city) for l in company.locations)


def completeness(company: Company, *, has_employees: bool | None = None) -> tuple[int, list[str]]:
    employees = has_employees if has_employees is not None else (
        company.company_wide_employee_count is not None
        or any(l.location_employee_count is not None for l in company.locations)
    )
    checks = {
        "website": bool(company.website),
        "address": _address_complete(company),
        "coordinates": any(l.latitude is not None for l in company.locations),
        "industry": company.industry not in (None, "", "unknown"),
        "employees": employees,
        "legal_name": bool(company.legal_name),
    }
    missing = [FIELD_LABELS[k] for k, ok in checks.items() if not ok]
    pct = round(sum(checks.values()) / len(checks) * 100)
    return pct, missing


def _primary_location(company: Company):
    located = [l for l in company.locations if l.latitude is not None]
    if located:
        return sorted(
            located,
            key=lambda l: (-CONFIDENCE_RANK.get(l.location_confidence or "none", 0), l.distance_km is None, l.distance_km or 0),
        )[0]
    return company.locations[0] if company.locations else None


def site_address(company: Company) -> dict[str, str | None]:
    """Address of the site that is shown (same location as its coordinates and distance).

    The company's own address often comes from the imprint and can be a head office in another city, so it is
    returned separately as ``other`` and never presented as the address of the local site.
    """
    loc = _primary_location(company)
    own = (company.street, company.postal_code, company.city if company.city != "Unknown" else None)
    if loc is None or loc.latitude is None:
        return {"street": own[0], "postal_code": own[1], "city": own[2], "other": None}
    other = None
    if own[0] and own[0] != loc.street:
        other = ", ".join(x for x in (own[0], " ".join(y for y in own[1:] if y)) if x)
    return {"street": loc.street, "postal_code": loc.postal_code, "city": loc.city, "other": other}


def industry_label(config: AppConfig, key: str | None) -> str:
    if not key or key == "unknown":
        return "Unknown"
    for ind in config.industries.industries:
        if ind.key == key:
            return ind.label_en
    return key.replace("_", " ").title()


def _sources_for(session: Session, company_ids: list[int]) -> dict[int, list[str]]:
    out: dict[int, set[str]] = defaultdict(set)
    if not company_ids:
        return {}
    rows = session.execute(
        select(ResearchEvidence.company_id, ResearchEvidence.field_name).where(
            ResearchEvidence.company_id.in_(company_ids),
            (ResearchEvidence.field_name.like("discovery:%")) | (ResearchEvidence.field_name == "website_check"),
        )
    )
    for cid, field in rows:
        out[cid].add("website" if field == "website_check" else field.split(":", 1)[1])
    order = {"overpass": 0, "wikidata": 1, "website": 2}
    return {cid: sorted(v, key=lambda s: order.get(s, 9)) for cid, v in out.items()}


def _site_statements(session: Session, campaign_id: int) -> dict[int, list[ResearchEvidence]]:
    """The stored site headcount statements of a campaign, by company."""
    out: dict[int, list[ResearchEvidence]] = defaultdict(list)
    for row in session.scalars(
        select(ResearchEvidence).join(Company, Company.id == ResearchEvidence.company_id)
        .where(Company.campaign_id == campaign_id, ResearchEvidence.field_name == employee_field("location"))
    ):
        out[row.company_id].append(row)
    return out


def _shown_site_count(company: Company, counts: list[headcount.SiteCount]) -> headcount.SiteCount | None:
    """The largest headcount recorded at a site, with the best support it has."""
    at_sites = {(l.id, l.location_employee_count) for l in company.locations if l.location_employee_count is not None}
    return max((c for c in counts if (c.location_id, c.count) in at_sites), key=lambda c: c.count, default=None)


def company_row(
    company: Company, config: AppConfig, sources: list[str], site_statements: Iterable[ResearchEvidence] = (),
) -> dict[str, Any]:
    loc = _primary_location(company)
    pct, missing = completeness(company)
    site_counts = headcount.site_counts(company, site_statements)
    onsite = _shown_site_count(company, site_counts)
    status = company.discovery_status or "new"
    address = site_address(company)
    return {
        "id": company.id,
        "name": company.name,
        "legal_name": company.legal_name,
        "website": company.website,
        "domain": company.domain,
        "street": address["street"],
        "postal_code": address["postal_code"],
        "city": address["city"],
        "company_address": address["other"],
        "country": company.country,
        "latitude": loc.latitude if loc else None,
        "longitude": loc.longitude if loc else None,
        # Same location as the address and coordinates above. Taking the minimum over all locations
        # paired a real address with the distance of a city-centre placeholder.
        "distance_km": loc.distance_km if loc else None,
        "distance_approx": bool(loc and (loc.location_confidence or "") in ("approximate", "none")),
        "industry": company.industry,
        "industry_label": industry_label(config, company.industry),
        "business_category": company.business_category,
        "employees_company_wide": company.company_wide_employee_count,
        "employees_onsite": onsite.count if onsite else None,
        # verified, estimated, or incomplete (an estimate without evidence, method or confidence)
        "employees_onsite_quality": onsite.quality if onsite else None,
        "employees_onsite_label": onsite.quality_label if onsite else None,
        "site_headcounts": [c.as_dict() for c in site_counts],
        "employee_info": company.employee_info,
        "sources": sources,
        "source_labels": [SOURCE_LABELS.get(s, s) for s in sources],
        "verification_status": company.verification_status.value,
        "stage": company.pipeline_stage.value,
        "canteen_status": company.canteen_status.value,
        "is_simulated": company.is_simulated,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "research_status": company.research_status or "needs_enrichment",
        "research_label": RESEARCH_LABELS.get(company.research_status or "needs_enrichment", "Needs enrichment"),
        "exclusion_reason": company.exclusion_reason,
        "exclusion_category": company.exclusion_category,
        "status_reason": company.status_reason,
        "industry_confidence": company.industry_confidence,
        "industry_reason": company.industry_reason,
        "industry_original": company.industry_original,
        "industry_manual": bool(company.industry_manual),
        "restored_manually": bool(company.restored_manually),
        "location_confidence": (loc.location_confidence if loc else None) or ("coordinates_only" if loc and loc.latitude is not None else "none"),
        "location_label": LOCATION_LABELS.get((loc.location_confidence if loc else None) or ("coordinates_only" if loc and loc.latitude is not None else "none"), ""),
        "location_note": loc.location_note if loc else None,
        "completeness": pct,
        "missing": missing,
        "locations": len(company.locations),
        "discovered_at": _iso(company.discovered_at),
        "first_run_id": company.first_run_id,
        "last_run_id": company.last_run_id,
    }


def _build_rows(session: Session, config: AppConfig, campaign_id: int) -> list[dict[str, Any]]:
    companies = list(session.scalars(
        select(Company).where(Company.campaign_id == campaign_id).order_by(Company.id).options(selectinload(Company.locations))))
    sources = _sources_for(session, [c.id for c in companies])
    statements = _site_statements(session, campaign_id)
    return [company_row(c, config, sources.get(c.id, []), statements.get(c.id, ())) for c in companies]


def load_company_rows(
    session: Session, config: AppConfig, campaign_id: int, *, where: Sequence[Any] = (), include_manual: bool = False,
) -> list[dict[str, Any]]:
    """Rows of a campaign, narrowed by extra SQL conditions. Companies entered by hand have no discovery status.

    The rows are shared between requests and must not be changed.
    """
    rows = cached(session, ("rows", campaign_id), lambda: _build_rows(session, config, campaign_id))
    wanted = select(Company.id).where(Company.campaign_id == campaign_id, *where)
    if not include_manual:
        wanted = wanted.where(Company.discovery_status.is_not(None))
    ids = set(session.scalars(wanted))
    return [r for r in rows if r["id"] in ids]


COMPLETENESS_FILTERS = {
    "high": lambda r: r["completeness"] >= 75,
    "medium": lambda r: 50 <= r["completeness"] < 75,
    "low": lambda r: r["completeness"] < 50,
    "missing_employees": lambda r: r["employees_company_wide"] is None and r["employees_onsite"] is None,
    "missing_website": lambda r: not r["website"],
    "missing_address": lambda r: "Street address" in r["missing"],
    "no_coordinates": lambda r: r["latitude"] is None,
}

_STAGE_ORDER = {s.value: i for i, s in enumerate(PipelineStage)}


def query_companies(
    rows: list[dict[str, Any]], *, q: str = "", industry: str = "", status: str = "", verification: str = "",
    completeness_filter: str = "", source: str = "", include_excluded: bool = False, sort: str = "distance",
    direction: str = "asc", page: int = 1, page_size: int = 25, fit: Mapping[int, tuple] | None = None,
) -> dict[str, Any]:
    needle = q.strip().lower()
    items = rows
    if not include_excluded and status != "excluded":
        items = [r for r in items if r["status"] != "excluded"]
    if needle:
        items = [r for r in items if needle in r["name"].lower() or needle in (r["domain"] or "") or needle in (r["city"] or "").lower()]
    if industry:
        items = [r for r in items if r["industry"] == industry]
    if status:
        items = [r for r in items if r["status"] == status]
    if verification:
        items = [r for r in items if r["verification_status"] == verification]
    if source:
        items = [r for r in items if source in r["sources"]]
    fn = COMPLETENESS_FILTERS.get(completeness_filter)
    if fn:
        items = [r for r in items if fn(r)]
    keyfuncs = {
        "distance": lambda r: None if r["distance_km"] is None else (r["distance_approx"], r["distance_km"]),
        "employees": lambda r: r["employees_onsite"] if r["employees_onsite"] is not None else r["employees_company_wide"],
        "name": lambda r: r["name"].lower(),
        "completeness": lambda r: r["completeness"],
        "discovered": lambda r: r["discovered_at"] or "",
        "industry": lambda r: None if r["industry"] in (None, "", "unknown") else r["industry_label"].lower(),
        "city": lambda r: r["city"].lower() if r["city"] else None,
        "stage": lambda r: _STAGE_ORDER[r["stage"]],
        "fit": lambda r: (fit or {}).get(r["id"]),
    }
    keyfunc = keyfuncs.get(sort, keyfuncs["distance"])
    known = [r for r in items if keyfunc(r) is not None]
    unknown = [r for r in items if keyfunc(r) is None]  # unknown values always sort last
    known.sort(key=lambda r: (keyfunc(r), r["name"].lower()), reverse=(direction == "desc"))
    if sort == "fit":
        unknown.sort(key=lambda r: r["name"].lower())
    items = known + unknown
    total = len(items)
    page_size = max(1, min(page_size, 100000))
    pages = max(1, -(-total // page_size))
    page = max(1, min(page, pages))
    return {
        "total": total, "page": page, "pages": pages, "page_size": page_size,
        "items": items[(page - 1) * page_size: page * page_size],
    }


def map_markers(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"id": r["id"], "name": r["name"], "lat": r["latitude"], "lon": r["longitude"], "status": r["status"],
         "industry": r["industry_label"], "distance_km": r["distance_km"], "city": r["city"]}
        for r in rows if r["latitude"] is not None and r["longitude"] is not None
    ]


def campaign_summary(session: Session, config: AppConfig, campaign_id: int) -> dict[str, Any]:
    """Backward-compatible view over the authoritative statistics service."""
    st = campaign_stats(session, campaign_id)
    d, r = st["discovery"], st["records"]
    return {
        "total": r["companies_total"], "active": r["active"], "excluded": r["excluded"], "by_status": {**r["by_status"], "excluded": r["excluded"]},
        "with_website": d["with_website"], "with_complete_address": d["with_complete_address"],
        "with_coordinates": d["with_coordinates"], "with_employee_info": d["with_employee_info"],
        "needs_enrichment": d["needs_research"], "by_source": d["by_source"], "stats": st,
    }


def _source_contribution(session: Session, campaign_id: int) -> dict[str, int]:
    rows = session.execute(
        select(ResearchEvidence.field_name, func.count(func.distinct(ResearchEvidence.company_id)))
        .join(Company, Company.id == ResearchEvidence.company_id)
        .where(Company.campaign_id == campaign_id, Company.discovery_status.is_not(None),
               Company.discovery_status != "excluded", ResearchEvidence.field_name.like("discovery:%"))
        .group_by(ResearchEvidence.field_name)
    )
    return {name.split(":", 1)[1]: int(n) for name, n in rows}


def company_detail(session: Session, config: AppConfig, company_id: int) -> dict[str, Any]:
    company = session.scalar(
        select(Company).where(Company.id == company_id)
        .options(selectinload(Company.locations), selectinload(Company.research_evidence),
                 selectinload(Company.decision_makers), selectinload(Company.buying_signals),
                 selectinload(Company.lead_score))
    )
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    sources = _sources_for(session, [company.id]).get(company.id, [])
    row = company_row(company, config, sources, company.research_evidence)
    evidence = sorted(
        (e for e in company.research_evidence if not e.field_name.startswith("verdict:")),
        key=lambda e: (e.retrieved_at, e.id),
    )
    row["evidence"] = [
        {"id": e.id, "field": e.field_name, "excerpt": e.excerpt, "value": e.value_text, "url": e.source_url,
         "verification": e.verification_status.value, "method": e.extraction_method.value,
         "retrieved_at": _iso(e.retrieved_at),
         "scope": scope_of_field(e.field_name) if is_employee_field(e.field_name) else None,
         "scope_label": SCOPE_LABELS.get(scope_of_field(e.field_name)) if is_employee_field(e.field_name) else None,
         "source": SOURCE_LABELS.get(e.field_name.split(":", 1)[1], e.field_name) if e.field_name.startswith("discovery:") else None}
        for e in evidence
    ]
    quality = {(h["location_id"], h["count"]): h["quality_label"] for h in row["site_headcounts"]}
    row["location_list"] = [
        {"label": l.label, "street": l.street, "postal_code": l.postal_code, "city": l.city, "latitude": l.latitude,
         "longitude": l.longitude, "distance_km": l.distance_km, "employees": l.location_employee_count,
         "employees_label": quality.get((l.id, l.location_employee_count)),
         "is_headquarters": l.is_headquarters, "confidence": l.location_confidence or "none",
         "confidence_label": LOCATION_LABELS.get(l.location_confidence or "none", ""), "note": l.location_note, "source": SOURCE_LABELS.get(l.source_key or "", l.source_key)}
        for l in sorted(company.locations, key=lambda x: (x.distance_km is None, x.distance_km or 0))
    ]
    runs = {}
    for rid in {company.first_run_id, company.last_run_id} - {None}:
        r = session.get(DiscoveryRun, rid)
        if r is not None:
            runs[rid] = r
    history = []
    if company.first_run_id in runs:
        history.append({"at": _iso(company.discovered_at), "text": f"First discovered in run #{company.first_run_id}"})
    for e in evidence:
        if e.field_name == "website_check":
            history.append({"at": _iso(e.retrieved_at), "text": "Official website checked: " + e.excerpt})
        elif e.field_name == "legal_name":
            history.append({"at": _iso(e.retrieved_at), "text": e.excerpt})
        elif is_employee_field(e.field_name) and e.extraction_method.value == "website_imprint":
            history.append({"at": _iso(e.retrieved_at), "text": "Employee statement found on website"})
        elif e.field_name.startswith("discovery:"):
            history.append({"at": _iso(e.retrieved_at), "text": f"Listed by {SOURCE_LABELS.get(e.field_name.split(':', 1)[1], e.field_name)}"})
    if company.last_run_id and company.last_run_id != company.first_run_id and company.last_run_id in runs:
        history.append({"at": _iso(runs[company.last_run_id].finished_at or runs[company.last_run_id].started_at),
                        "text": f"Re-confirmed in run #{company.last_run_id}"})
    seen: set[tuple] = set()
    row["history"] = [h for h in sorted(history, key=lambda h: h["at"] or "") if not ((h["at"], h["text"]) in seen or seen.add((h["at"], h["text"])))]
    row["decision_makers"] = len(company.decision_makers)
    row["buying_signals"] = len(company.buying_signals)
    row["lead_score"] = company.lead_score.score if company.lead_score else None
    row["canteen_status"] = company.canteen_status.value
    row["qualification"] = evaluate_company(session, company, company.campaign).as_dict()
    return row


# ============================================================================ CSV export
CSV_COLUMNS = [
    "id", "campaign", "name", "legal_name", "website", "domain", "street", "postal_code", "city", "company_address", "country",
    "latitude", "longitude", "distance_km", "industry", "business_category", "employees_company_wide",
    "employees_onsite", "employee_info", "status", "status_reason", "industry_confidence", "industry_reason", "location_confidence", "verification_status", "research_status", "exclusion_category", "exclusion_reason",
    "completeness_percent", "missing_information", "sources", "evidence_urls", "locations", "discovered_at",
    "pipeline_stage", "icp_confirmed", "icp_incomplete", "icp_negative",
    # verified and estimated site headcounts, kept apart; one line per statement, also when no known site matches it
    "employees_onsite_quality", "employees_onsite_method", "employees_onsite_confidence", "site_headcount_statements",
]
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value: Any) -> Any:
    """Neutralise spreadsheet formula injection: text starting with = + - @ tab or CR is prefixed with a quote."""
    if isinstance(value, str):
        stripped = value.lstrip(" ")
        if stripped.startswith(_FORMULA_PREFIXES):
            return "'" + value
    return value


def _cell(value: Any) -> Any:
    if value is None or value == "" or value == []:
        return "unknown"
    return csv_safe(value)


def _criteria_states(session: Session, campaign: Campaign) -> dict[int, list[str]]:
    """Per company: pipeline stage, then confirmed criteria, open points and contradicting evidence, kept apart."""
    evidence: dict[int, list[Any]] = defaultdict(list)
    for row in session.execute(
        select(ResearchEvidence.company_id, ResearchEvidence.field_name, ResearchEvidence.value_text, ResearchEvidence.location_id,
               ResearchEvidence.extraction_method, ResearchEvidence.verification_status, ResearchEvidence.confidence_level,
               ResearchEvidence.source_url, ResearchEvidence.excerpt)
        .join(Company, Company.id == ResearchEvidence.company_id).where(Company.campaign_id == campaign.id)
    ):
        evidence[row.company_id].append(row)
    criteria = icp.criteria_lookup(session)
    out = {}
    for company in session.scalars(select(Company).where(Company.campaign_id == campaign.id).options(selectinload(Company.locations))):
        result = icp.evaluate(company, evidence[company.id], criteria(company))
        out[company.id] = [
            company.pipeline_stage.value, "; ".join(icp.CRITERION_LABELS[c] for c in result.confirmed) or "none",
            "; ".join(REASON_LABELS[r] for r in result.incomplete_reasons) or "none",
            "; ".join(REASON_LABELS[r] for r in result.negative_reasons) or "none",
        ]
    return out


def _evidence_urls(session: Session, campaign: Campaign) -> dict[int, str]:
    """Every distinct source of a company, in the order the evidence was stored."""
    urls: dict[int, dict[str, None]] = defaultdict(dict)
    for cid, url in session.execute(
        select(ResearchEvidence.company_id, ResearchEvidence.source_url).join(Company, Company.id == ResearchEvidence.company_id)
        .where(Company.campaign_id == campaign.id).order_by(ResearchEvidence.id)
    ):
        urls[cid].setdefault(url)
    return {cid: " | ".join(found) for cid, found in urls.items()}


def _headcount_cells(row: dict[str, Any]) -> list[str]:
    """Quality, method and confidence of the shown site headcount, then every site statement with its source."""
    shown = next((h for h in row["site_headcounts"] if h["count"] == row["employees_onsite"] and h["location_id"] is not None
                  and h["quality"] == row["employees_onsite_quality"]), None)
    statements = " | ".join(
        f"{h['count']} {h['quality_label']}{'' if h['location_id'] is not None else ' (not tied to a known site)'}: {h['source_url'] or 'no source'}"
        for h in row["site_headcounts"])
    return [shown["quality"], shown["method_label"], shown["confidence"], statements] if shown else [None, None, None, statements]


def export_csv(session: Session, config: AppConfig, campaign: Campaign, rows: list[dict[str, Any]]) -> str:
    """UTF-8 CSV (with BOM, for Excel) of the given rows including evidence URLs."""
    urls, criteria_states = cached(
        session, ("export", campaign.id), lambda: (_evidence_urls(session, campaign), _criteria_states(session, campaign)))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        writer.writerow([
            _cell(v) for v in [
                r["id"], campaign.name, r["name"], r["legal_name"], r["website"], r["domain"], r["street"],
                r["postal_code"], r["city"], r["company_address"], r["country"], r["latitude"], r["longitude"], r["distance_km"],
                r["industry_label"], r["business_category"], r["employees_company_wide"], r["employees_onsite"],
                r["employee_info"], r["status_label"], r["status_reason"], r["industry_confidence"], r["industry_reason"],
                r["location_label"], r["verification_status"], r["research_label"], r["exclusion_category"],
                r["exclusion_reason"] or "none", r["completeness"], "; ".join(r["missing"]),
                "; ".join(r["source_labels"]), urls.get(r["id"], ""), r["locations"], r["discovered_at"],
                *criteria_states[r["id"]], *_headcount_cells(r),
            ]
        ])
    return "\ufeff" + buffer.getvalue()


# =============================================================== manual corrections
def restore_company(session: Session, cfg: DiscoveryConfig, company_id: int, note: str = "") -> Company:
    """Bring an excluded company back as a candidate. A manual decision: automatic rules never exclude it again."""
    company = session.scalar(select(Company).where(Company.id == company_id).options(selectinload(Company.locations)))
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    company.restored_manually = True
    company.exclusion_category = company.exclusion_reason = None
    company.status_reason = restore_note(note)  # kept in front of the reason by every later evaluation
    refresh_company_status(session, company, cfg)
    session.commit()
    return company


def override_industry(session: Session, cfg: DiscoveryConfig, company_id: int, industry: str, note: str = "") -> Company:
    """Set the industry by hand. The automatically inferred value is kept in `industry_original`."""
    valid = {i for g in cfg.industry_groups for i in g.industries} | {"unknown"}
    if industry not in valid:
        raise ValueError(f"Unknown industry '{industry}'")
    company = session.scalar(select(Company).where(Company.id == company_id).options(selectinload(Company.locations)))
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    if company.industry_original is None and not company.industry_manual:
        company.industry_original = company.industry
    company.industry, company.industry_manual = industry, True
    company.industry_confidence = "high"
    company.industry_reason = f"Set manually{': ' + note.strip() if note.strip() else ''} (automatic value: {company.industry_original})"[:300]
    if company.discovery_status is not None:
        # Also when excluded: the correction may remove the reason. Exclusions that rest on what the record is stay.
        refresh_company_status(session, company, cfg)
    session.commit()
    return company


def reset_industry(session: Session, cfg: DiscoveryConfig, company_id: int) -> Company:
    company = session.scalar(select(Company).where(Company.id == company_id).options(selectinload(Company.locations)))
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    if company.industry_manual and company.industry_original:
        company.industry, company.industry_manual = company.industry_original, False
        company.industry_confidence, company.industry_reason = "low", "Manual override removed; automatic value restored"
        verdicts.apply_industry(session, company, cfg)  # confidence and reason again rest on the stored evidence
        refresh_company_status(session, company, cfg)
        session.commit()
    return company
