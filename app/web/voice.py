"""The page of the simulated call: choose a company, talk, read what was said."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.api.routes.voice import Voice
from app.core.config_loader import config_for_settings
from app.core.errors import NotFoundError
from app.db.models import Company, VoiceCallSession
from app.modules.crm.service import APPOINTMENT_LABELS, STATUS_LABELS, find_companies
from app.modules.voice.config import DEFAULT, LANGUAGES
from app.modules.voice.service import RESULT
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.routes import render

router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
RESULTS = {
    "booked": "Appointment booked", "callback": "Callback agreed", "refused": "Not interested", "no_consent": "No consent, ended at once",
    "unqualified": "Not a fit, not qualified", "unclear": "Ended, not understood", "voicemail": "Mailbox reached", "hung_up": "Call ended early",
}


def _past(call: VoiceCallSession) -> dict[str, Any]:
    entries = call.transcript or []
    result = next((e for e in entries if e.get("who") == RESULT), {})
    at = result.get("appointment_at")
    return {
        "id": call.id, "language": call.language or DEFAULT, "company": call.company.name, "company_id": call.company_id, "started_at": call.started_at, "seconds": call.duration_seconds,
        "summary": call.summary, "recording": bool(call.recording_path), "result": RESULTS.get(result.get("result"), "Interrupted"), "turns": [e for e in entries if e.get("who") != RESULT],
        "appointment": f"{APPOINTMENT_LABELS.get(result['appointment_type'], 'Appointment')}, {datetime.fromisoformat(at):%d %b %Y, %H:%M}" if at else None,
    }


@router.get("/voice", response_class=HTMLResponse)
def voice_page(
    request: Request, voice: Voice, session: Annotated[Session, Depends(get_db)], settings: Annotated[Settings, Depends(get_settings_dep)],
    company: int | None = None, q: str = "",
) -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    number = campaign.id if campaign else None
    chosen = session.get(Company, company) if company else None
    if company and chosen is None:
        raise NotFoundError(f"Company {company} not found")
    history = chosen.campaign_id if chosen else number  # a call with another city's company is listed where it was made
    return render(
        request, settings, "voice.html", "voice", "Voice Agent", campaign=campaign, chosen=chosen, q=q.strip(), results=RESULTS, statuses=STATUS_LABELS,
        found=find_companies(session, number, q), languages=LANGUAGES,
        price={k: f"€{float(v):.2f}" for k, v in (("price_min", config_for_settings(settings).offer.meal_price_min_eur), ("price_max", config_for_settings(settings).offer.meal_price_max_eur))}, problems={k: voice.speech.missing(k) for k in LANGUAGES}, calls=[_past(c) for c in voice.recent(history)])
