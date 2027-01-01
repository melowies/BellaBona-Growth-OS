"""The CRM pages: the list of current entries with open tasks, and the history of one company."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import i18n
from app.api.deps import get_db, get_settings_dep
from app.db.base import utc_now
from app.db.models import CrmActivity, CrmStatus, FollowUpTask
from app.modules.companies.service import get_company
from app.modules.crm import service as crm
from app.modules.crm.clock import to_berlin
from app.modules.crm.words import note_words
from app.modules.qualification.service import count_real_qualified_leads, evaluate_company
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.routes import render, templates

HISTORY_LIMIT = 100
KINDS = {"": "All entries", "genuine": "Genuine only", "simulated": "Simulated only"}

router = APIRouter(include_in_schema=False)
Db = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]


def _german_time(value: datetime | None) -> str:
    return i18n.moment(to_berlin(value)) if value else ""


templates.env.filters["berlin"] = _german_time
templates.env.filters["note_words"] = note_words


@router.get("/crm", response_class=HTMLResponse)
def crm_page(request: Request, session: Db, settings: AppSettings, kind: str = "", status: str = "", q: str = "") -> HTMLResponse:
    campaign = resolve_campaign(request, session)
    number = campaign.id if campaign else None
    kind = kind if kind in KINDS else ""
    status = status if status in crm.STATUS_LABELS else ""
    groups = [
        {"key": key, "simulated": simulated, "entries": crm.current_entries(session, number, is_simulated=simulated, status=status or None)}
        for key, simulated in (("genuine", False), ("simulated", True)) if kind in ("", key)
    ]
    tasks = [t for t in crm.open_tasks(session, number) if kind in ("", "simulated" if t.is_simulated else "genuine")]
    return render(
        request, settings, "crm.html", "crm", "CRM", campaign=campaign, groups=groups, tasks=tasks, now=utc_now(), kind=kind, status=status,
        kinds=KINDS, statuses=crm.STATUS_LABELS, appointments=crm.APPOINTMENT_LABELS, q=q.strip(), found=crm.find_companies(session, number, q),
        qualified=count_real_qualified_leads(session, number) if campaign else 0)


@router.get("/crm/companies/{company_id}", response_class=HTMLResponse)
def crm_company(company_id: Annotated[int, Path(ge=1, lt=2**63)], request: Request, session: Db, settings: AppSettings) -> HTMLResponse:
    company = get_company(session, company_id)
    history = session.scalars(
        select(CrmActivity).where(CrmActivity.company_id == company.id).order_by(CrmActivity.occurred_at.desc(), CrmActivity.id.desc())
        .limit(HISTORY_LIMIT)).all()
    tasks = session.scalars(
        select(FollowUpTask).where(FollowUpTask.company_id == company.id, FollowUpTask.status.in_(crm.OPEN_TASKS))
        .order_by(FollowUpTask.due_at, FollowUpTask.id)).all()
    current = {
        simulated: session.scalar(
            select(CrmActivity).where(CrmActivity.company_id == company.id, CrmActivity.crm_status.is_not(None), CrmActivity.is_simulated.is_(simulated))
            .order_by(CrmActivity.id.desc()).limit(1))
        for simulated in (False, True)
    }
    return render(
        request, settings, "crm_company.html", "crm", f"{company.name}, CRM", company=company, evaluation=evaluate_company(session, company, company.campaign),
        history=history, history_limit=HISTORY_LIMIT, tasks=tasks, current=current, now=utc_now(), statuses=crm.STATUS_LABELS,
        appointments=crm.APPOINTMENT_LABELS, booked=CrmStatus.APPOINTMENT_BOOKED.value, new_id=lambda: f"web:{uuid.uuid4().hex}")
