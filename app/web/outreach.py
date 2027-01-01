"""The outreach page: which companies have drafts, and the drafts of one of them with the facts behind every sentence."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.api.routes.outreach import Outreach
from app.api.routes.research import Id, Research
from app.core.errors import ConfigurationError, NotFoundError, UnavailableError
from app.modules.outreach.service import OutreachService, Space
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.decisions_view import moment
from app.web.routes import render
from app.web.sales_brief import brief_view

log = logging.getLogger(__name__)
router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
STATUS = {"pending_approval": ("Waiting for approval", "amber"), "approved": ("Approved, not sent", "count-person"), "rejected": ("Rejected", "red"), "withdrawn": ("Needs a new decision", "red")}
WRITERS = {"ai": "Local AI model, checked against the facts", "template": "Text template"}


def _segments(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The text cut into its sentences, with the breaks between them, so that nothing is shown that is not in the text."""
    rest, out = message["body"], []
    for s in message["sentences"]:
        before, found, after = rest.partition(s["text"])
        if found:
            out += [{"text": before}, {"text": s["text"], "kind": s["kind"], "marks": s["marks"], "by": s["by"]}]
            rest = after
    return [s for s in (*out, {"text": rest}) if s["text"]]


def _message(m: dict[str, Any]) -> dict[str, Any]:
    label, colour = STATUS[m["status"]]
    return m | {"segments": _segments(m), "status_label": label, "status_colour": colour, "writer": WRITERS[m["generator"]], "at": moment(m["at"]), "written_at": moment(m["written_at"]) if m.get("written_at") else None, "length": len(m["body"]),
                "versions": [v | {"ended_at": moment(v["ended_at"])} for v in m["versions"]]}


def _view(service: OutreachService, space: Space, company: int | None, persona: str | None, language: str | None, city: str | None = None) -> dict[str, Any]:
    texts = service.language(language)
    listed = service.companies(space, company, texts.language, city)
    known = {c["id"] for c in listed["companies"]}
    if company is not None and company not in known:
        raise NotFoundError(f"Company {company} is not in this list")
    chosen = company or (listed["companies"][0]["id"] if listed["companies"] else None)
    detail = service.company(space, chosen, persona, texts.language) if chosen else None
    plan = []
    if detail:
        for s in detail["sequences"]:
            s["messages"] = [_message(m) for m in s["messages"]]
            plan += [{"day": m["day"], "channel": s["channel"], "channel_label": s["label"], "label": m["label"], "id": m["id"], "status": m["status"]} for m in s["messages"]]
    entry = next((c for c in listed["companies"] if c["id"] == chosen), None)
    return {"space": space, "language": texts.language, "language_name": texts.language_name, "listed": listed, "detail": detail, "entry": entry, "plan": sorted(plan, key=lambda p: (p["day"], p["channel"])), "ai_on": service.config.ai.enabled,
            "max_day": service.config.max_day}


@router.get("/partials/research/company/{company_id}/brief", response_class=HTMLResponse)
def sales_brief(company_id: Id, request: Request, service: Outreach, research: Research, settings: Annotated[Settings, Depends(get_settings_dep)]) -> HTMLResponse:
    """Loaded after the page, so that a problem with the research database never breaks it. Empty outside the Top 10."""
    try:
        brief = brief_view(service, research, company_id)
    except (UnavailableError, ConfigurationError) as exc:
        log.warning("The sales brief is not shown: %s", exc.message)
        brief = None
    return render(request, settings, "partials/sales_brief.html", "companies", "Companies", brief=brief) if brief else HTMLResponse("")


@router.get("/outreach", response_class=HTMLResponse)
def outreach_page(
    request: Request, service: Outreach, settings: Annotated[Settings, Depends(get_settings_dep)], space: Space = "real", company: Id | None = None, persona: str | None = None,
    language: str | None = None, session: Session = Depends(get_db),
) -> HTMLResponse:
    template = "partials/outreach_view.html" if request.headers.get("HX-Request") else "outreach.html"
    return render(request, settings, template, "outreach", "Outreach", **_view(service, space, company, persona, language, campaign.city if (campaign := resolve_campaign(request, session)) else None))
