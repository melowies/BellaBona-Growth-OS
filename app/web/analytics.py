"""The Analytics page: the assumptions, the forecast they lead to, and its one-page export."""

from __future__ import annotations

import base64
import logging
from datetime import date
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings_dep
from app.api.origin import require_own_origin
from app import i18n
from app.core.errors import InvalidRequestError
from app.modules.economics.actuals import read_actuals
from app.modules.economics.config import KIND_LABELS, load_economics, read_values
from app.modules.economics.model import TARGET, calculate, cost_basis, count, double_cost_texts, drivers, euro, scenarios
from app.modules.economics.pdf import print_one_page
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.routes import WEB_DIR, render, templates

logger = logging.getLogger("app.analytics")
router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
templates.env.filters["euro"] = euro
templates.env.filters["count"] = count
templates.env.filters["ondate"] = i18n.day
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings_dep)]


def _view(request: Request, session: Session, settings: Settings) -> dict[str, Any]:
    config = load_economics(settings)
    values, problems = read_values(config, dict(request.query_params))
    forecast = calculate(config, values)
    campaign = resolve_campaign(request, session)
    planned = config.values()
    query = urlencode({k: f"{n:.10g}" for k, n in values.items() if n != planned[k]})
    matches = None
    try:
        found = request.app.state.research.fit_counts(campaign.city if campaign else None)
        matches = found["confirmed"] + found["estimated"] if found["researched"] else None
    except Exception:  # the forecast must show without the research database
        logger.warning("The forecast is shown without the research matches", exc_info=True)
    return {"scenarios": scenarios(config, values, matches), "drivers": drivers(config, values), "basis": cost_basis(config, values), "matches": matches, "eco": config, "values": values, "problems": problems, "f": forecast, "double": double_cost_texts(config, forecast), "target": TARGET, "query": f"?{query}" if query else "",
            "records": read_actuals(session, campaign.id if campaign else None), "kind_labels": KIND_LABELS, "inputs": {i.key: i for i in config.inputs}}


@router.get("/analytics", response_class=HTMLResponse)
def analytics_page(request: Request, session: Db, settings: Config) -> HTMLResponse:
    view = _view(request, session, settings)
    if not request.headers.get("HX-Request"):
        return render(request, settings, "analytics.html", "analytics", "Analytics", partial=False, **view)
    response = render(request, settings, "partials/analytics_results.html", "analytics", "Analytics", partial=True, **view)
    response.headers["HX-Replace-Url"] = "/analytics" + view["query"]  # a reload keeps the changed values
    return response


@lru_cache(maxsize=1)
def _fonts() -> dict[str, str]:
    """Inside the page, so that it prints the same without this server."""
    names = {"serif": "newsreader-latin-600-normal", "normal": "dm-sans-latin-400-normal", "bold": "dm-sans-latin-700-normal"}
    return {k: base64.b64encode((WEB_DIR / "static/fonts" / f"{n}.woff2").read_bytes()).decode() for k, n in names.items()}


def _plan(request: Request, session: Session, settings: Settings) -> str:
    view = _view(request, session, settings)
    if view["problems"]:
        raise InvalidRequestError(" ".join(view["problems"].values()))
    return templates.env.get_template("analytics_plan.html").render(**view, fonts=_fonts(), today=date.today(), public=settings.app_env == "demo")


@router.get("/analytics/plan", response_class=HTMLResponse)
def plan_page(request: Request, session: Db, settings: Config) -> HTMLResponse:
    return HTMLResponse(_plan(request, session, settings))


@router.get("/analytics/plan.pdf")
def plan_pdf(request: Request, session: Db, settings: Config) -> Response:
    return Response(print_one_page(_plan(request, session, settings)), media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="bella-bona-30-day-plan.pdf"'})
