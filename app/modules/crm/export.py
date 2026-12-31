"""The CRM as a CSV: one row per company and kind of entry, genuine rows first."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime

from sqlalchemy.orm import Session

from app.db.base import utc_now
from app.db.models import CrmActivity, PipelineStage
from app.discovery.service import csv_safe
from app.modules.crm import service as crm
from app.modules.crm.clock import to_berlin

COLUMNS = (
    "entry_type", "company_id", "company_name", "crm_status", "status_since", "next_step", "next_step_due", "next_step_done",
    "appointment_type", "appointment_at", "note", "qualified_lead", "pipeline_stage",
)
_CELL_LIMIT = 32_000
# A program that splits a line at semicolons must not find a formula behind one either.
_LATER_FORMULA = re.compile(r"(;[\s\"']*)(?=[=+\-@])")


def export_csv(session: Session, campaign_id: int) -> tuple[str, str]:
    open_ids = {t.activity_id for t in crm.open_tasks(session, campaign_id)}
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for is_simulated in (False, True):
        for entry in crm.current_entries(session, campaign_id, is_simulated=is_simulated):
            writer.writerow([_cell(v) for v in _row(entry, open_ids)])
    return f"crm-{to_berlin(utc_now()):%Y-%m-%d}.csv", "\ufeff" + buffer.getvalue()


def _row(e: CrmActivity, open_ids: set[int | None]) -> tuple[object, ...]:
    company = e.company
    qualified = not e.is_simulated and not company.is_simulated and company.pipeline_stage == PipelineStage.QUALIFIED
    return (
        "SIMULATED" if e.is_simulated else "genuine", company.id, company.name, crm.STATUS_LABELS.get(e.crm_status, e.crm_status),
        _time(e.occurred_at), e.next_step, _time(e.next_step_due_at), "no" if e.id in open_ids else "yes",
        crm.APPOINTMENT_LABELS.get(e.appointment_type, e.appointment_type), _time(e.appointment_at), e.description,
        "yes" if qualified else "no", company.pipeline_stage.value,
    )


def _time(value: datetime | None) -> str | None:
    return f"{to_berlin(value):%Y-%m-%d %H:%M}" if value else None


def _cell(value: object) -> object:
    if not isinstance(value, str):
        return "" if value is None else value
    text = str(csv_safe(" ".join(value.split())))
    return _LATER_FORMULA.sub(lambda m: m.group() + "'", text)[:_CELL_LIMIT]
