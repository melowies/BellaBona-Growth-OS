"""Receives the form of the calculator preview. The public page never sends here: this application is only reachable on this computer."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.origin import require_own_origin
from app.core.errors import ConflictError, InvalidRequestError
from app.modules.lead_magnet.service import Enquiry, take_enquiry
from app.web.context import resolve_campaign

router = APIRouter(prefix="/calculator", tags=["calculator"], dependencies=[Depends(require_own_origin)])


class EnquiryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=2, max_length=200)
    company: str = Field(min_length=2, max_length=200)
    email: str = Field(max_length=320, pattern=r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>.]{2,}$")
    employees: int = Field(ge=1, le=1_000_000)
    consent: StrictBool
    calculation: str = Field(default="", max_length=1000)
    website: str = Field(default="", max_length=500, description="A trap: people do not see this field, so only programs fill it")

    @field_validator("name", "company")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("must be one line of text")
        return value


@router.post("/enquiries")
def receive(body: EnquiryRequest, request: Request, session: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    if body.website:
        return {"stored": False}  # a program gets no hint what gave it away
    campaign = resolve_campaign(request, session)
    if campaign is None:
        raise InvalidRequestError("Create a campaign first")
    enquiry = Enquiry(body.id, body.name, body.company, body.email, body.employees, body.consent, body.calculation)
    try:
        # Everything that arrives here was typed into the preview on this computer, so it is always a test.
        result = take_enquiry(session, campaign, enquiry, is_simulated=True)
        session.commit()
    except IntegrityError as exc:  # the same form, sent twice at the same moment
        session.rollback()
        raise ConflictError("This enquiry is already being saved") from exc
    return {"stored": True, "created": result.created, "lead_id": result.lead.id, "company_id": result.lead.company_id}
