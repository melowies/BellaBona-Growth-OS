from __future__ import annotations

import logging

import platform
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app import i18n
from app.i18n.jinja import StaticTexts
from app.demo import guide
from app.discovery.service import LOCATION_LABELS, STATUS_LABELS
from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.core.config_loader import AppConfig, sanitize_providers
from app.core.errors import ConfigurationError
from app.core.safety import describe_simulation
from app.db.migrations import current_schema_version
from app.db.models import Campaign, ResearchEvidence
from app.db.models.enums import PipelineStage
from app.modules.acceptance.service import accepted_evidence
from app.modules.capabilities.service import MODULES, _dialect
from app.modules.companies.service import get_company
from app.modules.dashboard.view import STAGE_LABELS, build_dashboard
from app.modules.economics.config import load_economics
from app.modules.economics.model import calculate
from app.modules.qualification.service import evaluate_company
from app.research.config import load_research_config
from app.web import live
from app.settings import Settings
from app.web.context import (
    CAMPAIGN_COOKIE,
    NAV,
    NAV_GROUPS,
    group_of,
    humanize,
    list_campaign_options,
    resolve_campaign,
    safe_next,
)
from app.web.company_list import (
    COMPLETENESS_LABELS, PAGE_SIZES, VERIFICATION_LABELS, ListState, company_initials, company_logo, list_companies,
)
from app.web.decisions_view import words
from app.web.evidence import TEMPLATE_FILTERS, TEMPLATE_GLOBALS, evidence_groups, evidence_rows, state_counts
from app.web.results_view import ranking_view

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
templates.env.add_extension(StaticTexts)
templates.env.filters["humanize"] = humanize


def asset(path: str) -> str:
    """Static URL that changes with the file, so browsers never run a stale script or stylesheet."""
    try:
        version = int((WEB_DIR / "static" / path).stat().st_mtime)
    except OSError:
        return f"/static/{path}"
    return f"/static/{path}?v={version}"


templates.env.globals["asset"] = asset
templates.env.globals["company_initials"] = company_initials
templates.env.globals["company_logo"] = company_logo
templates.env.globals.update(TEMPLATE_GLOBALS)
templates.env.filters.update(TEMPLATE_FILTERS)


def _format_datetime(value: Any) -> str:
    return i18n.moment(value, "UTC")


templates.env.filters["dt"] = _format_datetime

logger = logging.getLogger(__name__)
router = APIRouter(include_in_schema=False)


class ContentLanguage(BaseModel):
    language: Literal["en", "de"]



def shell_context(request: Request, settings: Settings) -> dict[str, Any]:
    """Campaign selector data; degrades to an empty selector if the database is unavailable."""
    try:
        with request.app.state.session_factory() as session:
            options = list_campaign_options(session)
            active = resolve_campaign(request, session)
            return {
                "campaign_options": [{"id": c.id, "name": c.name, "city": c.city} for c in options],
                "active_campaign": {"id": active.id, "name": active.name, "city": active.city,
                                    "content_language": active.content_language}
                if active
                else None,
            }
    except Exception:  # noqa: BLE001 - the shell must still render error pages
        return {"campaign_options": [], "active_campaign": None}


def _base_context(request: Request, settings: Settings, active: str, title: str) -> dict[str, Any]:
    shell = shell_context(request, settings)
    campaign = shell["active_campaign"]
    return {
        "nav": NAV,
        "nav_groups": NAV_GROUPS,
        "active": active,
        "active_group": group_of(active),
        "page_title": title,
        "env_name": settings.app_env,
        "demo": getattr(request.app.state, "demo", False),
        "version": __version__,
        "simulation_mode": settings.simulation_mode,
        "stage_labels": STAGE_LABELS,
        "request_path": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        # Called by the demo bar only: parts of a page do not need it.
        "guide_stops": lambda: guide.stops(request, campaign["city"] if campaign else None),
        **shell,
    }


def render(
    request: Request, settings: Settings, template: str, active: str, title: str, **extra: Any
) -> HTMLResponse:
    context = _base_context(request, settings, active, title)
    context.update(extra)
    return templates.TemplateResponse(request, template, context)


@router.get("/context/campaign")
def switch_campaign(
    request: Request,
    campaign_id: int,
    next: str = "/",
    session: Session = Depends(get_db),
) -> RedirectResponse:
    """Select the active campaign. Only a cookie changes; no campaign data is written or removed."""
    response = RedirectResponse(safe_next(next), status_code=303)
    if session.get(Campaign, campaign_id) is not None:
        response.set_cookie(
            CAMPAIGN_COOKIE, str(campaign_id), max_age=60 * 60 * 24 * 365, samesite="lax", httponly=True
        )
    return response


@router.get("/context/language")
def switch_language(lang: str, next: str = "/") -> RedirectResponse:
    """Language of the interface. Only a cookie changes; the language of generated texts belongs to the campaign."""
    response = RedirectResponse(safe_next(next), status_code=303)
    if lang in i18n.LANGUAGES:
        response.set_cookie(i18n.COOKIE, lang, max_age=60 * 60 * 24 * 365, samesite="lax", httponly=True)
    return response


@router.get("/context/reset")
def reset_preferences(next: str = "/") -> RedirectResponse:
    response = RedirectResponse(safe_next(next), status_code=303)
    for cookie in (CAMPAIGN_COOKIE, i18n.COOKIE):
        response.delete_cookie(cookie)
    return response


@router.post("/context/content-language", dependencies=[Depends(require_own_origin)])
def switch_content_language(body: ContentLanguage, request: Request, session: Session = Depends(get_db)) -> dict[str, str]:
    """Language new texts for customers start with in the active campaign. Existing texts stay as they are."""
    campaign = resolve_campaign(request, session)
    if campaign is None:
        raise HTTPException(409, "Create a campaign first")
    campaign.content_language = body.language
    session.commit()
    return {"language": campaign.content_language}


def _research_fits(request: Request, city: str | None) -> dict[str, object] | None:
    """Overview stays usable when the research database does not."""
    try:
        return request.app.state.research.fit_counts(city)
    except Exception:
        logger.warning("Research matches are not shown on Overview", exc_info=True)
        return None


def _research_top(request: Request, city: str | None) -> dict[str, Any] | None:
    """The same ranking as the Research page, so that Overview never shows a second, different order."""
    try:
        view = ranking_view(request.app.state.research.ranking(city=city))
    except Exception:
        logger.warning("The research Top 10 is not shown on Overview", exc_info=True)
        return None
    return view if view["top"] else None


def _planned_cost_per_lead(settings: Settings) -> float | None:
    """The forecast of the Analytics page at its planned assumptions, shown beside the still empty actual figure."""
    try:
        economics = load_economics(settings)
        return calculate(economics, economics.values()).cost
    except ConfigurationError:
        logger.warning("The forecast is not shown on Overview", exc_info=True)
        return None


def _overview_context(request: Request, session: Session, config: AppConfig, settings: Settings) -> dict[str, Any]:
    campaign = resolve_campaign(request, session)
    city = campaign.city if campaign else None
    data = build_dashboard(session, config, campaign.id if campaign else None, research=_research_fits(request, city))
    return {"d": data, "summary": data["summary"], "verification_labels": VERIFICATION_LABELS,
            "ranking": _research_top(request, city), "money": i18n.euro, "planned_cpl": _planned_cost_per_lead(settings)}


@router.get("/", response_class=HTMLResponse)
def overview(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    return render(request, settings, "overview.html", "overview", "Overview", **_overview_context(request, session, config, settings))


@router.get("/partials/overview", response_class=HTMLResponse)
def overview_partial(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    return render(request, settings, "partials/overview_content.html", "overview", "Overview",
                  **_overview_context(request, session, config, settings))


def _research_limit(settings: Settings) -> int | None:
    """Companies per research job. None if the research settings cannot be read: then the list has no checkboxes."""
    try:
        return load_research_config(settings).max_companies_per_job
    except ConfigurationError:
        return None


@router.get("/companies", response_class=HTMLResponse)
def companies(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    try:
        proposed = request.app.state.research.list_view()
    except Exception:  # the company list must open when the research database cannot be read
        logger.warning("Research results are not available for the company list", exc_info=True)
        proposed = {}
    data = list_companies(session, config, campaign, ListState.parse(request.query_params), proposed)
    response = render(
        request, settings, "companies.html", "companies", "Companies", campaign=campaign, **data,
        stages=[(s.value, STAGE_LABELS[s.value]) for s in PipelineStage],
        verification_labels=VERIFICATION_LABELS, completeness_labels=COMPLETENESS_LABELS, page_sizes=PAGE_SIZES,
        research_limit=None if getattr(request.app.state, "demo", False) else _research_limit(settings),
    )
    if request.headers.get("HX-Request"):
        # The address bar always holds the exact state, without empty or invalid parameters.
        here, current = data["state"].here, request.headers.get("HX-Current-URL", "")
        response.headers["HX-Push-Url"] = "false" if current.endswith(request.url.netloc + here) else here
    return response


@router.get("/companies/{company_id}/drawer", response_class=HTMLResponse)
def company_drawer(
    company_id: int,
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    company = get_company(session, company_id)
    evaluation = evaluate_company(session, company, company.campaign)
    labels = {i.key: i.label_en for i in config.industries.industries}
    return render(
        request,
        settings,
        "partials/company_drawer.html",
        "companies",
        company.name,
        company=company,
        evaluation=evaluation,
        industry_labels=labels,
        verification_labels=VERIFICATION_LABELS,
    )


@router.get("/companies/{company_id}", response_class=HTMLResponse)
def company_detail(
    company_id: int,
    request: Request,
    back: str = "",
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    company = get_company(session, company_id)  # NotFoundError -> 404 page
    evaluation = evaluate_company(session, company, company.campaign)
    labels = {i.key: i.label_en for i in config.industries.industries}
    evidence = evidence_rows(company.research_evidence, labels)
    return render(
        request,
        settings,
        "company_detail.html",
        "companies",
        company.name,
        company=company,
        evaluation=evaluation,
        discovery_status_labels=STATUS_LABELS,
        # Rebuilt from parsed values, so the parameter can only ever lead back to this list.
        back_url=f"{ListState.from_query(back).here}#co-{company.id}",
        industry_labels=labels,
        verification_labels=VERIFICATION_LABELS,
        location_labels=LOCATION_LABELS,
        evidence=evidence,
        evidence_groups=evidence_groups(evidence),
        evidence_counts=state_counts(evidence),
        accepted={number: words(d) for number, d in accepted_evidence(session, company).items()},
    )


@router.get("/discovery", response_class=HTMLResponse)
def discovery_page(
    request: Request,
    city: str = "",
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    from app.discovery.geo import CityResolver

    manager = request.app.state.discovery
    resolver = CityResolver(session, config)
    cities = resolver.list_cities()
    keys = {c.key for c in cities}
    selected = city if city in keys else ""
    if not selected:
        campaign = resolve_campaign(request, session)
        selected = campaign.city if campaign and campaign.city in keys else config.cities.default_city
    boot = {
        "cities": [
            {"key": c.key, "name": c.name, "latitude": c.latitude, "longitude": c.longitude,
             "default_radius_km": c.default_radius_km, "source": c.source}
            for c in cities
        ],
        "selected_city": selected,
        "defaults": manager.cfg.defaults.model_dump(),
        "industry_groups": [g.model_dump() for g in manager.cfg.industry_groups],
        "labels": {"status": STATUS_LABELS, "verification": VERIFICATION_LABELS, "completeness": COMPLETENESS_LABELS},
    }
    return render(request, settings, "discovery.html", "discovery", "Discover", boot=boot, page_sizes=PAGE_SIZES, live_cities=config.cities.cities,
                  browser_map=live.browser_map_on(settings), city_research=live.city_research_on(settings),
                  saved_towns=sum(1 for _ in (settings.resolved_config_dir / "map_snapshots").glob("*.json")))


def _industry_options(request: Request, config: AppConfig) -> list[tuple[str, str]]:
    manager = request.app.state.discovery
    keys = {i for g in manager.cfg.industry_groups for i in g.industries}
    labels = {i.key: i.label_en for i in config.industries.industries}
    options = sorted(((k, labels.get(k, k.replace("_", " ").title())) for k in keys), key=lambda kv: kv[1])
    return [("unknown", "Unknown")] + options


def _render_discovery_drawer(request, settings, session, config, company_id: int) -> HTMLResponse:
    from app.discovery.service import company_detail

    detail = company_detail(session, config, company_id)
    # The same records as before: internal classification verdicts belong to the full profile.
    kept = [e["id"] for e in detail["evidence"]]
    rows = session.scalars(select(ResearchEvidence).where(ResearchEvidence.id.in_(kept)))
    groups = evidence_groups(evidence_rows(rows, {i.key: i.label_en for i in config.industries.industries}))
    return render(
        request, settings, "partials/discovery_drawer.html", "discovery", "Company",
        c=detail, evidence_groups=groups, verification_labels=VERIFICATION_LABELS,
        industry_options=_industry_options(request, config),
    )


@router.get("/discovery/companies/{company_id}/drawer", response_class=HTMLResponse)
def discovery_company_drawer(
    company_id: int, request: Request, session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep), config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    return _render_discovery_drawer(request, settings, session, config, company_id)


@router.post("/discovery/companies/{company_id}/restore", response_class=HTMLResponse)
async def discovery_company_restore(
    company_id: int, request: Request, session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep), config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    from urllib.parse import parse_qs

    from app.discovery.service import restore_company

    form = parse_qs((await request.body()).decode("utf-8"))
    restore_company(session, request.app.state.discovery.cfg, company_id, (form.get("note") or [""])[0][:200])
    return _render_discovery_drawer(request, settings, session, config, company_id)


@router.post("/discovery/companies/{company_id}/industry", response_class=HTMLResponse)
async def discovery_company_industry(
    company_id: int, request: Request, session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep), config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    from urllib.parse import parse_qs

    from app.discovery.service import override_industry

    form = parse_qs((await request.body()).decode("utf-8"))
    try:
        override_industry(session, request.app.state.discovery.cfg, company_id, (form.get("industry") or ["unknown"])[0],
                          (form.get("note") or [""])[0][:200])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _render_discovery_drawer(request, settings, session, config, company_id)


@router.delete("/discovery/companies/{company_id}/industry", response_class=HTMLResponse)
def discovery_company_industry_reset(
    company_id: int, request: Request, session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep), config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    from app.discovery.service import reset_industry

    reset_industry(session, request.app.state.discovery.cfg, company_id)
    return _render_discovery_drawer(request, settings, session, config, company_id)


@router.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    from app.core.config_loader import campaign_defaults_for_city

    simulation = describe_simulation(settings)
    campaign = resolve_campaign(request, session)
    defaults = campaign_defaults_for_city(config)
    industry_labels = {i.key: i.label_en for i in config.industries.industries}
    persona_labels = {p.key: p.title_en for p in config.personas.personas}
    return render(
        request,
        settings,
        "settings.html",
        "settings",
        "Settings",
        config=config,
        defaults=defaults,
        campaign=campaign,
        industry_labels=industry_labels,
        persona_labels=persona_labels,
        providers=sanitize_providers(config.providers),
        simulation=simulation,
        dialect=_dialect(settings),
        schema_version=current_schema_version(request.app.state.engine),
        python_version=platform.python_version(),
        modules=MODULES,
        campaigns_total=len(list_campaign_options(session)),
    )
