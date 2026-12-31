"""The research pages: start panel, progress and the research line of a company. Everything is rendered here, so a reload,
a second tab and a restart show the same. A problem with the research database is shown in these parts only."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.api.routes.acceptance import MAX_REVIEW
from app.api.routes.research import Id, Research
from app.core.config_loader import AppConfig
from app.core.errors import ConfigurationError, GrowthOSError, NotFoundError, UnavailableError
from app.db.models import Company
from app.modules.acceptance.service import finding_ids
from app.research import queue as q
from app.research.scoring_config import load_scoring_rules
from app.research.service import ResearchService
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.decisions_view import add_decisions
from app.web.research_view import COMPANY_LABELS, STAGE_LABELS, STATE_LABELS, job_line, job_view, runtime_notice, span
from app.web.results_view import live_record, ranking_view, research_section, score_section
from app.web.routes import render

router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


def _progress(research: ResearchService, wanted: int | None) -> dict[str, object]:
    """The job to show and the other ones. An unusable database becomes a message instead of an error page."""
    try:
        jobs = research.jobs()
        shown = wanted or next((j["id"] for j in jobs if j["state"] in q.ACTIVE), jobs[0]["id"] if jobs else None)
        if shown is None:
            return {"job": None, "earlier": [], "problem": None}
        job = research.job(shown)
        states = load_scoring_rules(research.settings).file.states
        view = job_view(job, research.runtime() if job["state"] in q.ACTIVE else None, prospects={k: s.label for k, s in states.items()})
        return {"job": view, "earlier": [job_line(j) for j in jobs if j["id"] != shown], "problem": None}
    except UnavailableError as exc:
        return {"job": None, "earlier": [], "problem": exc.message}


@router.get("/research", response_class=HTMLResponse)
def research_page(
    request: Request, research: Research, settings: AppSettings, job: Id | None = None, city: str = "", session: Session = Depends(get_db),
) -> HTMLResponse:
    cities = research.cities.cities()
    keys = {c.key for c in cities}
    if city not in keys:
        campaign = resolve_campaign(request, session)
        city = campaign.city if campaign and campaign.city in keys else cities[0].key
    return render(
        request, settings, "research.html", "companies", "Research", cities=cities, city=city, limit=research.config.max_companies_per_job,
        wanted=job, **_progress(research, job))


@router.get("/partials/research/progress", response_class=HTMLResponse)
def research_progress(request: Request, research: Research, settings: AppSettings, job: Id | None = None) -> HTMLResponse:
    return render(request, settings, "partials/research_progress.html", "companies", "Research", wanted=job, **_progress(research, job))


@router.get("/partials/research/city", response_class=HTMLResponse)
def research_city(
    request: Request, research: Research, settings: AppSettings, city: str, count: Annotated[int, Query(ge=1)],
) -> HTMLResponse:
    """Which companies of a city would be next, before anything starts."""
    count = min(count, research.config.max_companies_per_job)
    context: dict[str, object] = {"problem": None}
    try:
        found = research.candidates(city)
        chosen = found.companies[:count]
        context |= {
            "city": found.city, "count": count, "left": len(found.companies), "names": [name for _, name, _ in chosen],
            "without_website": sum(not website for *_, website in chosen), "time": _time(research, len(chosen) or count),
        }
    except GrowthOSError as exc:
        context["problem"] = exc.message
    return render(request, settings, "partials/research_city.html", "companies", "Research", **context)


def _time(research: ResearchService, count: int) -> dict[str, object]:
    estimate = research.estimate(count)
    return {"text": span(estimate["low"], estimate["high"]), "measured": estimate["measured"]}


@router.get("/partials/research/start", response_class=HTMLResponse)
def research_start(
    request: Request, research: Research, settings: AppSettings, ids: Annotated[str, Query(max_length=4000)], session: Session = Depends(get_db),
) -> HTMLResponse:
    """The confirmation before a job over certain companies."""
    wanted = list(dict.fromkeys(int(i) for i in ids.split(",") if i.isascii() and i.isdigit() and len(i) < 19))
    config = research.config
    known = {c.id: c for c in session.execute(select(Company.id, Company.name, Company.website).where(Company.id.in_(wanted[:500])))}
    companies = [known[i] for i in wanted if i in known]
    context: dict[str, object] = {
        "companies": companies, "gone": len(wanted) - len(companies), "without_website": [c.name for c in companies if not (c.website or "").strip()],
        "limit": config.max_companies_per_job, "budget": config.budget, "problem": None, "blocking": None, "time": None, "notice": None}
    try:
        active = research.status()["active_job"]
        context["blocking"] = active and {**active, "label": STATE_LABELS[active["state"]].lower()}
        context["time"] = _time(research, len(companies))
        context["notice"] = runtime_notice(research.runtime())
    except UnavailableError as exc:
        context["problem"] = exc.message
    return render(request, settings, "partials/research_start.html", "companies", "Research", **context)


@router.get("/partials/research/company/{company_id}", response_class=HTMLResponse)
def research_company(company_id: Id, request: Request, research: Research, settings: AppSettings) -> HTMLResponse:
    """One line on the research state of a company. Loaded on its own, so it can never break the page around it."""
    line: dict[str, object] = {"text": "Not researched yet.", "job": None}
    try:
        last = research.last_of(company_id)
        if last is not None:
            line = {"text": _state_line(last), "job": last["job_id"]}
    except UnavailableError:
        line = {"text": "The research state is not available at the moment.", "job": None}
    return render(request, settings, "partials/research_company.html", "companies", "Research", line=line)


@router.get("/partials/research/company/{company_id}/results", response_class=HTMLResponse)
def research_results(
    company_id: Id, request: Request, research: Research, settings: AppSettings, config: AppConfig = Depends(get_config_dep), session: Session = Depends(get_db),
) -> HTMLResponse:
    """Proposed facts and proposed score of a company, loaded after the page for the same reason."""
    return render(request, settings, "partials/research_results.html", "companies", "Research", max_review=MAX_REVIEW, **_proposals(company_id, research, settings, config, session))


@router.get("/partials/research/company/{company_id}/review", response_class=HTMLResponse)
def research_review(
    company_id: Id, request: Request, research: Research, settings: AppSettings, keys: Annotated[str, Query(max_length=30 * MAX_REVIEW)] = "",
    config: AppConfig = Depends(get_config_dep), session: Session = Depends(get_db),
) -> HTMLResponse:
    """The selected facts side by side with their quotations, before one decision about all of them."""
    context = _proposals(company_id, research, settings, config, session)
    wanted = {k for k in keys.split(",") if k}
    facts = [f for g in (context["found"] or {"groups": []})["groups"] for f in g["facts"] if (d := f["decision"]) and "refused" in d and d["key"] in wanted]
    for fact in facts:
        d = fact["decision"]
        d["left_out"] = d["refused"] or (f"The company record says: {d['conflict']}. Replace it on its own." if d["conflict"] else None) or (
            f"Compare it with its source and accept it on its own: {d['look']}." if d["look"] else None)
    return render(request, settings, "partials/research_review.html", "companies", "Research", company_id=company_id, facts=facts, problem=context["problem"],
                  acceptable=sum(not f["decision"]["left_out"] for f in facts), gone=len(wanted) - len(facts), selected=len(wanted))


def _proposals(company_id: int, research: ResearchService, settings: Settings, config: AppConfig, session: Session) -> dict[str, object]:
    live = live_record(session, company_id)
    if live is None:
        raise NotFoundError(f"Company {company_id} not found")
    context: dict[str, object] = {"problem": None, "found": None, "score": None, "score_problem": None}
    try:
        data = research.results(company_id)
        context["found"] = research_section(data, live, {i.key: i.label_en for i in config.industries.industries})
        if context["found"]:
            context |= {"score_problem": data["score_problem"], "score": None if data["score_problem"] else score_section(data, load_scoring_rules(settings))}
            doubts = research.doubts(company_id, finding_ids(data["results"].facts or []))
            add_decisions(session, company_id, data["results"], context["found"], context["score"], doubts)
    except (UnavailableError, ConfigurationError) as exc:
        context["problem"] = exc.message
    return context


@router.get("/partials/research/ranking", response_class=HTMLResponse)
def research_ranking(
    request: Request, research: Research, settings: AppSettings, city: str | None = None, session: Session = Depends(get_db),
) -> HTMLResponse:
    """The Top 10 and the companies worth researching next, for today."""
    names = {c.key: c.name for c in research.cities.cities()}
    if city is None:
        campaign = resolve_campaign(request, session)
        city = campaign.city if campaign else ""
    city = city if city in names else ""  # "": every city
    context: dict[str, object] = {"ranking": None, "problem": None, "ranked_city": city, "ranked_cities": []}
    try:
        context["ranking"] = ranking_view(research.ranking(city=city or None))
        context["ranked_cities"] = [(k, names.get(k, k)) for k in sorted({*research.researched_cities(), *([city] if city else [])})]
    except (UnavailableError, ConfigurationError) as exc:
        context["problem"] = exc.message
    return render(request, settings, "partials/research_ranking.html", "companies", "Research", **context)


def _state_line(last: dict[str, object]) -> str:
    state = last["state"]
    if state == q.DONE:
        return "Researched. The results are proposals and do not change this record."
    if state == q.FAILED:
        return "The last research of this company failed."
    if state == q.CANCELLED:
        return "The last research was cancelled before this company was finished."
    if last["job_state"] in (q.PAUSED, q.PAUSING):
        return "In a research job that is paused."
    stage = STAGE_LABELS.get(str(last["stage"]), str(last["stage"])).lower()
    return f"In research: {stage}." if state == q.WORKING else f"In research: {COMPANY_LABELS[str(state)].lower()}, next step {stage}."
