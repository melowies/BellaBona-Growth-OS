from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import Response as RawResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.core.config_loader import AppConfig
from app.core.errors import NotFoundError
from app.db.models import Campaign
from app.db.models.discovery import DiscoveryRun
from app.discovery import service
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import CityNotFoundError, CityResolver
from app.discovery.http import PoliteHttp
from app.discovery.pipeline import Criteria
from app.discovery.runner import ACTIVE_STATUSES, DiscoveryManager
from app.discovery.stats import campaign_stats, run_stats
from app.settings import Settings
from app.web.company_list import company_initials, company_logo

router = APIRouter(prefix="/discovery", tags=["discovery"])
CAMPAIGN_COOKIE = "bb_campaign"


def get_manager(request: Request) -> DiscoveryManager:
    return request.app.state.discovery


class RunRequest(BaseModel):
    city: str = Field(min_length=1, max_length=120)
    radius_km: float = Field(default=25, gt=0, le=100)
    min_employees: int = Field(default=50, ge=0, le=100000)
    industries: list[str] = Field(default_factory=list)
    target: int = Field(default=50, ge=1, le=1000)
    stop_at_target: bool = False
    include_unknown_employees: bool = True


class RestoreRequest(BaseModel):
    note: str = Field(default="", max_length=200)


class IndustryRequest(BaseModel):
    industry: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=200)


class CityRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)


def _resolver(request: Request, session: Session, config: AppConfig, manager: DiscoveryManager) -> CityResolver:
    factory = manager.http_factory
    http = factory(session_factory=manager.session_factory) if factory else PoliteHttp(
        manager.cfg.http, session_factory=manager.session_factory
    )
    return CityResolver(session, config, http)


def _city_dict(city) -> dict[str, Any]:
    return {
        "key": city.key, "name": city.name, "country": city.country, "latitude": city.latitude,
        "longitude": city.longitude, "default_radius_km": city.default_radius_km, "source": city.source,
    }


def provider_report(manager: DiscoveryManager, last_run: DiscoveryRun | None) -> list[dict[str, Any]]:
    """Source availability: configured state plus the outcome of the most recent run."""
    last = (last_run.providers or {}) if last_run else {}
    out = []
    for key, st in manager.cfg.providers.items():
        run_state = last.get(key, {})
        out.append({
            "key": key, "label": st.label, "kind": st.kind, "enabled": st.enabled,
            "status": run_state.get("status") if st.enabled else "disabled",
            "reason": st.disabled_reason if not st.enabled else run_state.get("error"),
            "last_run_raw": run_state.get("raw"),
        })
    return out


@router.get("/config")
def discovery_config(
    request: Request, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
    manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    cfg: DiscoveryConfig = manager.cfg
    cities = CityResolver(session, config).list_cities()
    return {
        "cities": [_city_dict(c) for c in cities],
        "default_city": config.cities.default_city,
        "defaults": cfg.defaults.model_dump(),
        "industry_groups": [g.model_dump() for g in cfg.industry_groups],
        "providers": provider_report(manager, None),
    }


@router.post("/cities", status_code=201)
def add_city(
    body: CityRequest, request: Request, session: Session = Depends(get_db),
    config: AppConfig = Depends(get_config_dep), manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    """Resolve a German city by name (OpenStreetMap Nominatim) and store it for later use. No code edit needed."""
    city = _resolver(request, session, config, manager).get(body.name)
    return _city_dict(city)


@router.get("/state")
def state(
    request: Request, city: str, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
    manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    """Everything the Discover page needs for one city: campaign (if any), latest run, summary."""
    resolved = CityResolver(session, config).get(city, allow_lookup=False)
    campaign = session.scalar(select(Campaign).where(Campaign.city == resolved.key).order_by(Campaign.is_default.desc(), Campaign.id))
    latest = active = None
    summary = None
    stats = None
    if campaign is not None:
        runs = service.list_runs(session, campaign_id=campaign.id, limit=20)
        latest = runs[0] if runs else None
        active = next((r for r in runs if r.status in ACTIVE_STATUSES), None)
        summary = service.campaign_summary(session, config, campaign.id)
        stats = summary["stats"]
    shown = active or latest
    return {
        "city": _city_dict(resolved),
        "campaign": {"id": campaign.id, "name": campaign.name} if campaign else None,
        "run": service.run_to_dict(shown) if shown else None,
        "summary": summary,
        "stats": stats,
        "providers": provider_report(manager, latest),
    }


def _refuse_while_active(session: Session, campaign_id: int, where: str = "this campaign") -> None:
    """Two runs of one campaign at a time would save the same companies twice."""
    busy = session.scalar(
        select(DiscoveryRun.id).where(DiscoveryRun.campaign_id == campaign_id, DiscoveryRun.status.in_(ACTIVE_STATUSES))
    )
    if busy is not None:
        raise HTTPException(409, f"A discovery run (#{busy}) is already active for {where}")


@router.post("/runs", status_code=201)
def start_run(
    body: RunRequest, request: Request, response: Response, session: Session = Depends(get_db),
    config: AppConfig = Depends(get_config_dep), manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    cfg = manager.cfg
    unknown = [k for k in body.industries if cfg.group(k) is None]
    if unknown:
        raise HTTPException(422, f"Unknown industry groups: {', '.join(unknown)}")
    city = _resolver(request, session, config, manager).get(body.city)
    criteria = Criteria(
        radius_km=body.radius_km, min_employees=body.min_employees, industries=body.industries, target=body.target,
        language=cfg.defaults.language, stop_at_target=body.stop_at_target,
        include_unknown_employees=body.include_unknown_employees, max_saved=cfg.defaults.max_saved_per_run,
    )
    campaign = service.ensure_campaign_for_city(session, config, cfg, city, criteria)
    _refuse_while_active(session, campaign.id, city.name)
    run = service.create_run(session, campaign, city, criteria)
    session.commit()
    manager.start(run.id)
    response.set_cookie(CAMPAIGN_COOKIE, str(campaign.id), max_age=60 * 60 * 24 * 365, samesite="lax", httponly=True)
    return service.run_to_dict(run)


@router.get("/runs")
def runs(
    campaign_id: int | None = None, limit: int = 100, session: Session = Depends(get_db),
) -> dict[str, Any]:
    items = service.list_runs(session, campaign_id=campaign_id, limit=min(limit, 200))
    campaigns = {c.id: c.name for c in session.scalars(select(Campaign))}
    out = []
    for r in items:
        d = service.run_to_dict(r)
        d["campaign_name"] = campaigns.get(r.campaign_id)
        out.append(d)
    return {"runs": out}


@router.get("/runs/{run_id}")
def run_detail(run_id: int, after: int = 0, session: Session = Depends(get_db)) -> dict[str, Any]:
    run = service.get_run(session, run_id)
    data = service.run_to_dict(run)
    events = service.events_after(session, run_id, after)
    data["events"] = events
    data["last_seq"] = events[-1]["seq"] if events else after
    return data


def _require_run(session: Session, run_id: int) -> DiscoveryRun:
    return service.get_run(session, run_id)


@router.post("/runs/{run_id}/pause")
def pause(run_id: int, session: Session = Depends(get_db), manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    _require_run(session, run_id)
    if not manager.pause(run_id):
        raise HTTPException(409, "Run is not active")
    return {"ok": True}


@router.post("/runs/{run_id}/resume")
def resume(run_id: int, session: Session = Depends(get_db), manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    _require_run(session, run_id)
    if not manager.resume(run_id):
        raise HTTPException(409, "Run is not active")
    return {"ok": True}


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: int, session: Session = Depends(get_db), manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    _require_run(session, run_id)
    if not manager.cancel(run_id):
        raise HTTPException(409, "Run is not active")
    return {"ok": True}


@router.get("/runs/{run_id}/stats")
def run_statistics(run_id: int, session: Session = Depends(get_db)) -> dict[str, Any]:
    return run_stats(session, _require_run(session, run_id))


@router.post("/runs/{run_id}/retry-failed")
def retry_failed(
    run_id: int, include_deferred: bool = False, session: Session = Depends(get_db),
    manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    run = _require_run(session, run_id)
    # An older run can be reopened from the history while a newer one is active.
    _refuse_while_active(session, run.campaign_id)
    retried = manager.retry_failed(run_id, include_deferred=include_deferred)
    if not retried:
        raise HTTPException(409, "This run has no incomplete sources to retry")
    return {"ok": True, "providers": retried}


@router.post("/runs/{run_id}/rerun", status_code=201)
def rerun(
    run_id: int, response: Response, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
    manager: DiscoveryManager = Depends(get_manager),
) -> dict[str, Any]:
    """Start a new run with the exact criteria of a previous one. Results are merged idempotently."""
    old = _require_run(session, run_id)
    campaign = session.get(Campaign, old.campaign_id)
    _refuse_while_active(session, campaign.id)
    city = CityResolver(session, config).get(old.city_key, allow_lookup=False)
    run = service.create_run(session, campaign, city, Criteria.from_dict(old.criteria, manager.cfg), rerun_of_id=old.id)
    session.commit()
    manager.start(run.id)
    response.set_cookie(CAMPAIGN_COOKIE, str(campaign.id), max_age=60 * 60 * 24 * 365, samesite="lax", httponly=True)
    return service.run_to_dict(run)


# --------------------------------------------------------------------------- companies
def _campaign_or_404(session: Session, campaign_id: int) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise NotFoundError(f"Campaign {campaign_id} not found")
    return campaign


@router.get("/campaigns/{campaign_id}/companies")
def companies(
    campaign_id: int, q: str = "", industry: str = "", status: str = "", verification: str = "",
    completeness: str = "", source: str = "", include_excluded: bool = False, sort: str = "distance",
    direction: str = Query("asc", pattern="^(asc|desc)$"), page: int = 1, page_size: int = 25,
    session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
) -> dict[str, Any]:
    _campaign_or_404(session, campaign_id)
    rows = service.load_company_rows(session, config, campaign_id)
    result = service.query_companies(
        rows, q=q, industry=industry, status=status, verification=verification, completeness_filter=completeness,
        source=source, include_excluded=include_excluded, sort=sort, direction=direction, page=page, page_size=min(page_size, 200),
    )
    # The same company mark as on the Companies page, for the rows of this page only.
    result["items"] = [{**r, "initials": company_initials(r["name"]), "logo": company_logo(r["domain"])} for r in result["items"]]
    result["all_total"] = len(rows) if include_excluded else sum(r["status"] != "excluded" for r in rows)
    result["industries"] = sorted({(r["industry"], r["industry_label"]) for r in rows if r["status"] != "excluded"})
    return result


@router.get("/campaigns/{campaign_id}/map")
def map_data(campaign_id: int, include_excluded: bool = False, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep)) -> dict[str, Any]:
    _campaign_or_404(session, campaign_id)
    rows = service.load_company_rows(session, config, campaign_id)
    if not include_excluded:
        rows = [r for r in rows if r["status"] != "excluded"]
    markers = service.map_markers(rows)
    return {"markers": markers, "total": len(rows), "without_coordinates": len(rows) - len(markers)}


@router.get("/campaigns/{campaign_id}/summary")
def summary(campaign_id: int, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep)) -> dict[str, Any]:
    _campaign_or_404(session, campaign_id)
    return service.campaign_summary(session, config, campaign_id)


@router.get("/campaigns/{campaign_id}/stats")
def campaign_statistics(campaign_id: int, session: Session = Depends(get_db), manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    _campaign_or_404(session, campaign_id)
    return campaign_stats(session, campaign_id, manager.cfg)


@router.get("/campaigns/{campaign_id}/export.csv")
def export(
    campaign_id: int, q: str = "", industry: str = "", status: str = "", verification: str = "",
    completeness: str = "", source: str = "", include_excluded: bool = False, sort: str = "distance",
    direction: str = "asc", ids: str = "", session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
) -> RawResponse:
    campaign = _campaign_or_404(session, campaign_id)
    rows = service.load_company_rows(session, config, campaign_id)
    # Export every matching row, not just one page.
    items = service.query_companies(
        rows, q=q, industry=industry, status=status, verification=verification, completeness_filter=completeness,
        source=source, include_excluded=include_excluded, sort=sort, direction=direction, page=1,
        page_size=max(len(rows), 1),
    )["items"]
    selected = {int(i) for i in ids.split(",") if i.strip().isdigit()}
    if selected:
        items = [r for r in items if r["id"] in selected]
    body = service.export_csv(session, config, campaign, items)
    filename = f"companies-{campaign.city}-{len(items)}.csv"
    return RawResponse(
        content=body.encode("utf-8"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/companies/{company_id}")
def company(company_id: int, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep)) -> dict[str, Any]:
    return service.company_detail(session, config, company_id)


@router.post("/companies/{company_id}/restore")
def restore(company_id: int, body: RestoreRequest, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
            manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    service.restore_company(session, manager.cfg, company_id, body.note)
    return service.company_detail(session, config, company_id)


@router.post("/companies/{company_id}/industry")
def set_industry(company_id: int, body: IndustryRequest, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
                 manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    try:
        service.override_industry(session, manager.cfg, company_id, body.industry, body.note)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return service.company_detail(session, config, company_id)


@router.delete("/companies/{company_id}/industry")
def clear_industry(company_id: int, session: Session = Depends(get_db), config: AppConfig = Depends(get_config_dep),
                   manager: DiscoveryManager = Depends(get_manager)) -> dict[str, Any]:
    service.reset_industry(session, manager.cfg, company_id)
    return service.company_detail(session, config, company_id)
