"""CRM changes and export. Same protection as the research routes: own address, own origin, JSON only."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.origin import require_own_origin
from app.db.models import AppointmentType, CrmStatus
from app.modules.crm import service as crm
from app.modules.crm.export import export_csv

router = APIRouter(prefix="/crm", tags=["crm"], dependencies=[Depends(require_own_origin)])
Id = Annotated[int, Path(ge=1, lt=2**63)]
Db = Annotated[Session, Depends(get_db)]


class StatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: CrmStatus
    is_simulated: StrictBool  # never assumed: whoever writes an entry says which kind it is
    note: str | None = Field(default=None, max_length=crm.NOTE_LIMIT)
    next_step: str | None = Field(default=None, max_length=300)
    next_step_due_on: date | None = None
    appointment_type: AppointmentType | None = None
    appointment_at: datetime | None = None
    external_id: str | None = Field(default=None, pattern=r"^web:[0-9a-f]{32}$")


class TaskRequest(BaseModel):
    done: StrictBool


@router.post("/companies/{company_id}/status")
def change_status(company_id: Id, body: StatusRequest, session: Db) -> dict[str, Any]:
    due = body.next_step_due_on
    result = crm.record_status(
        session, company_id, body.status, is_simulated=body.is_simulated, note=body.note, next_step=body.next_step,
        next_step_due_at=datetime.combine(due, time(17)) if due else None, appointment_type=body.appointment_type,
        appointment_at=body.appointment_at, external_id=body.external_id)
    return {"activity_id": result.activity.id, "task_id": result.task and result.task.id, "created": result.created,
            "status": result.activity.crm_status, "is_simulated": result.activity.is_simulated}


@router.post("/tasks/{task_id}")
def change_task(task_id: Id, body: TaskRequest, session: Db) -> dict[str, Any]:
    task = crm.set_task_done(session, task_id, body.done)
    return {"task_id": task.id, "status": task.status.value}


@router.get("/export.csv")
def export(session: Db, campaign_id: Annotated[int, Query(ge=1, lt=2**63)]) -> Response:
    name, body = export_csv(session, campaign_id)
    return Response(body.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
