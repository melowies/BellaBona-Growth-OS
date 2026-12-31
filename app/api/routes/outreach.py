"""Outreach drafts. There is no request that sends anything. The same checks of Host, Origin and content type as for research."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.api.origin import require_own_origin
from app.api.routes.research import Id
from app.modules.outreach.export import to_csv, to_markdown
from app.modules.outreach.service import OutreachService, Space

router = APIRouter(prefix="/outreach/{space}", tags=["outreach"], dependencies=[Depends(require_own_origin)])


def get_outreach(request: Request) -> OutreachService:
    return request.app.state.outreach


Outreach = Annotated[OutreachService, Depends(get_outreach)]
Day = Annotated[StrictInt, Field(ge=0, le=365)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerateRequest(_Body):
    persona: Annotated[str, Field(max_length=80)] | None = None
    language: Annotated[str, Field(max_length=8)] | None = None  # without it the default of config/outreach.yaml
    use_ai: StrictBool = True
    replace: StrictBool = False  # confirms that approved or edited drafts are replaced


class VersionRequest(_Body):
    version: StrictInt  # the text the person saw


class RegenerateRequest(VersionRequest):
    use_ai: StrictBool = True


class RejectRequest(VersionRequest):
    reason: str = Field(default="", max_length=500)


class EditRequest(VersionRequest):
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(max_length=6000)


class TimingRequest(_Body):
    days: list[Day] = Field(min_length=1, max_length=8)


@router.get("/companies")
def companies(space: Space, service: Outreach, language: str | None = None) -> dict[str, Any]:
    return service.companies(space, language=language)


@router.get("/companies/{company_id}")
def company(space: Space, company_id: Id, service: Outreach, persona: str | None = None, language: str | None = None) -> dict[str, Any]:
    return service.company(space, company_id, persona, language)


@router.post("/companies/{company_id}/generate")
def generate(space: Space, company_id: Id, body: GenerateRequest, service: Outreach) -> dict[str, Any]:
    return service.generate(space, company_id, body.persona, language=body.language, use_ai=body.use_ai, replace=body.replace)


@router.post("/messages/{message_id}/regenerate")
def regenerate(space: Space, message_id: Id, body: RegenerateRequest, service: Outreach) -> dict[str, Any]:
    return service.regenerate(space, message_id, body.version, use_ai=body.use_ai)


@router.post("/messages/{message_id}/edit")
def edit(space: Space, message_id: Id, body: EditRequest, service: Outreach) -> dict[str, Any]:
    return service.edit(space, message_id, body.version, body.subject, body.body)


@router.post("/messages/{message_id}/approve")
def approve(space: Space, message_id: Id, body: VersionRequest, service: Outreach) -> dict[str, Any]:
    return service.decide(space, message_id, body.version, approve=True)


@router.post("/messages/{message_id}/reject")
def reject(space: Space, message_id: Id, body: RejectRequest, service: Outreach) -> dict[str, Any]:
    return service.decide(space, message_id, body.version, approve=False, reason=body.reason)


@router.post("/sequences/{sequence_id}/timing")
def timing(space: Space, sequence_id: Id, body: TimingRequest, service: Outreach) -> dict[str, Any]:
    return service.set_days(space, sequence_id, body.days)


@router.get("/export.{kind}")
def export(space: Space, kind: Literal["csv", "md"], service: Outreach, company_id: Id | None = None) -> Response:
    rows, today = service.exportable(space, company_id), date.today().isoformat()
    text = to_csv(rows) if kind == "csv" else to_markdown(rows, simulation=space == "simulation", made_on=today)
    name = f"outreach-drafts-{'SIMULATION' if space == 'simulation' else 'real'}-{today}.{kind}"
    return Response(text, media_type="text/csv; charset=utf-8" if kind == "csv" else "text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})
