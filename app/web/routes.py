from __future__ import annotations

import platform
from pathlib import Path
from typing import Any

from fastapi import HTTPException, APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app.discovery.service import LOCATION_LABELS, STATUS_LABELS
from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.core.config_loader import AppConfig, sanitize_providers
from app.core.safety import describe_simulation
from app.db.migrations import current_schema_version
from app.db.models import Campaign, ResearchEvidence
from app.db.models.enums import PipelineStage
from app.modules.capabilities.service import MODULES, _dialect
from app.modules.companies.service import get_company
from app.modules.dashboard.view import STAGE_LABELS, build_dashboard
from app.modules.qualification.service import evaluate_company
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
from app.web.evidence import TEMPLATE_FILTERS, TEMPLATE_GLOBALS, evidence_groups, evidence_rows, state_counts

WEB_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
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
    return value.strftime("%d %b %Y, %H:%M UTC") if value else ""


templates.env.filters["dt"] = _format_datetime

router = APIRouter(include_in_schema=False)

# Honest descriptions of modules that are not built yet. Nothing here is operational.
PLACEHOLDERS: dict[str, dict[str, Any]] = {
    "outreach": {
        "title": "Outreach",
        "art": "outreach",
        "summary": "Draft sequences for named, relevant contacts. Nothing leaves the system without human approval.",
        "scope": [
            "Persona-based message drafts in German",
            "Human approval queue before any message is released",
            "Sequence tracking per company and contact",
        ],
        "needs": "Qualified prospects with named contacts. Sending stays blocked while simulation mode is on.",
    },
    "voice": {
        "title": "Voice Agent",
        "art": "voice",
        "summary": "Simulated qualification conversations and their outcomes.",
        "scope": [
            "Call session records with transcript and outcome",
            "Genuine-interest signal feeding the qualification gate",
            "Strict separation of simulated and real calls",
        ],
        "needs": "The conversation engine. No calls are placed, and simulated calls never count as qualified leads.",
    },
    "creative": {
        "title": "Creative Studio",
        "art": "creative",
        "summary": "Briefs and asset drafts for campaign channels.",
        "scope": [
            "Creative briefs per channel and audience",
            "Asset drafts with review status",
            "No claims beyond verified offer facts",
        ],
        "needs": "Verified offer facts in configuration. Nothing is published automatically.",
    },
    "crm": {
        "title": "CRM",
        "art": "crm",
        "summary": "Activity timeline and follow-up tasks per company.",
        "scope": [
            "Per-company activity timeline",
            "Follow-up task management",
            "Pipeline stage history",
        ],
        "needs": "Companies and outreach activity. The data model exists; the workflow screens do not.",
    },
    "lead-magnet": {
        "title": "Lead Magnet",
        "art": "calculator",
        "summary": "A public lunch-benefit calculator that captures inbound leads with consent.",
        "scope": [
            "Savings calculator for corporate lunch benefits (German, customer-facing)",
            "Consent-based inbound lead capture",
            "Inbound leads kept separate from discovered companies",
        ],
        "needs": "Calculation rules and wording to be confirmed. Tax and benefit figures must be labelled as estimates.",
    },
    "analytics": {
        "title": "Analytics",
        "art": "analytics",
        "summary": "Funnel, cost and performance reporting beyond the Overview summary.",
        "scope": [
            "Funnel conversion by stage, real versus simulated",
            "Cost per qualified lead",
            "Campaign progress over time",
        ],
        "needs": "Several days of real campaign data. Historical trends are not shown until they exist.",
    },
}


def shell_context(request: Request, settings: Settings) -> dict[str, Any]:
    """Campaign selector data; degrades to an empty selector if the database is unavailable."""
    try:
        with request.app.state.session_factory() as session:
            options = list_campaign_options(session)
            active = resolve_campaign(request, session)
            return {
                "campaign_options": [{"id": c.id, "name": c.name, "city": c.city} for c in options],
                "active_campaign": {"id": active.id, "name": active.name, "city": active.city}
                if active
                else None,
            }
    except Exception:  # noqa: BLE001 - the shell must still render error pages
        return {"campaign_options": [], "active_campaign": None}


def _base_context(request: Request, settings: Settings, active: str, title: str) -> dict[str, Any]:
    return {
        "nav": NAV,
        "nav_groups": NAV_GROUPS,
        "active": active,
        "active_group": group_of(active),
        "page_title": title,
        "env_name": settings.app_env,
        "version": __version__,
        "simulation_mode": settings.simulation_mode,
        "stage_labels": STAGE_LABELS,
        "request_path": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        **shell_context(request, settings),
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


@router.get("/", response_class=HTMLResponse)
def overview(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    data = build_dashboard(session, config, campaign.id if campaign else None)
    return render(request, settings, "overview.html", "overview", "Overview", d=data, summary=data["summary"],
                  verification_labels=VERIFICATION_LABELS)


@router.get("/partials/overview", response_class=HTMLResponse)
def overview_partial(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    data = build_dashboard(session, config, campaign.id if campaign else None)
    return render(
        request, settings, "partials/overview_content.html", "overview", "Overview", d=data, summary=data["summary"],
        verification_labels=VERIFICATION_LABELS,
    )


@router.get("/companies", response_class=HTMLResponse)
def companies(
    request: Request,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    config: AppConfig = Depends(get_config_dep),
) -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    data = list_companies(session, config, campaign, ListState.parse(request.query_params))
    response = render(
        request, settings, "companies.html", "companies", "Companies", campaign=campaign, **data,
        stages=[(s.value, STAGE_LABELS[s.value]) for s in PipelineStage],
        verification_labels=VERIFICATION_LABELS, completeness_labels=COMPLETENESS_LABELS, page_sizes=PAGE_SIZES,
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
    return render(request, settings, "discovery.html", "discovery", "Discover", boot=boot, page_sizes=PAGE_SIZES)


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


def _placeholder_view(key: str):
    page = PLACEHOLDERS[key]

    def view(
        request: Request,
        session: Session = Depends(get_db),
        settings: Settings = Depends(get_settings_dep),
        config: AppConfig = Depends(get_config_dep),
    ) -> HTMLResponse:
        campaign = resolve_campaign(request, session) if page.get("show_campaign_config") else None
        labels = {i.key: i.label_en for i in config.industries.industries}
        return render(
            request,
            settings,
            "placeholder.html",
            key,
            page["title"],
            page=page,
            campaign=campaign,
            industry_labels=labels,
        )

    view.__name__ = f"placeholder_{key.replace('-', '_')}"
    return view


for _key in PLACEHOLDERS:
    router.add_api_route(f"/{_key}", _placeholder_view(_key), methods=["GET"], response_class=HTMLResponse)
