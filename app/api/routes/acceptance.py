"""Decisions of a person about proposed facts. The same checks of Host, Origin and content type as for research."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.origin import require_own_origin
from app.api.routes.research import Id
from app.modules.acceptance.service import AcceptanceService, history
from app.research.display import plain_text

router = APIRouter(prefix="/research/companies/{company_id}", tags=["research"], dependencies=[Depends(require_own_origin)])
KEY = r"^[0-9a-f]{20}$"
Key = Annotated[str, Path(pattern=KEY)]
MAX_REVIEW = 50  # facts in one review: about what a person can still compare with its sources


def get_acceptance(request: Request) -> AcceptanceService:
    return AcceptanceService(request.app.state.session_factory, request.app.state.research)


Acceptance = Annotated[AcceptanceService, Depends(get_acceptance)]


class Nothing(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AcceptRequest(Nothing):
    replace: StrictBool = False  # confirms that a different value of the record is replaced


class ReviewRequest(Nothing):
    """Facts a person reviewed together, by name. There is no request for "all of them"."""

    accept: StrictBool
    keys: Annotated[list[Annotated[str, Field(pattern=KEY)]], Field(min_length=1, max_length=MAX_REVIEW)]


@router.post("/facts/{key}/accept")
def accept(company_id: Id, key: Key, body: AcceptRequest, service: Acceptance) -> dict[str, Any]:
    return service.decide(company_id, key, accept=True, replace=body.replace)


@router.post("/facts/{key}/reject")
def reject(company_id: Id, key: Key, body: Nothing, service: Acceptance) -> dict[str, Any]:
    return service.decide(company_id, key, accept=False)


@router.post("/decisions")
def decide_many(company_id: Id, body: ReviewRequest, service: Acceptance) -> dict[str, Any]:
    return service.decide_many(company_id, list(dict.fromkeys(body.keys)), accept=body.accept)


@router.get("/decisions")
def decisions(company_id: Id, session: Session = Depends(get_db)) -> dict[str, Any]:
    """The audit history, newest first: also undone decisions, with the values they changed."""
    return {"decisions": [{
        "id": d.id, "state": "undone" if d.undone else "accepted" if d.accepted else "rejected", "decision": "accepted" if d.accepted else "rejected", "by": d.by, "at": d.at,
        "undone_by": d.note.get("undone_by"), "undone_at": d.note.get("undone_at"), "batch": d.note.get("batch"), "field": d.note["field"], "value": plain_text(str(d.note["text"])),
        "quotation": plain_text(str(d.note.get("quotation") or "")), "url": d.note.get("url"), "date": d.note.get("date"), "confidence": d.note.get("confidence"),
        "replaced": d.note.get("replaced"), "to_compare": d.note.get("to_compare"),
        "changes": [{"table": c["table"], "id": c["id"], "created": bool(c.get("created")), "before": c.get("before"), "after": c.get("after")} for c in d.note.get("changes") or ()],
    } for d in history(session, company_id)]}


@router.post("/decisions/{decision_id}/undo")
def undo(company_id: Id, decision_id: Id, body: Nothing, service: Acceptance) -> dict[str, Any]:
    return service.undo(company_id, decision_id)
