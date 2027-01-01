"""Creative Studio: orders, review, test figures and export. Nothing here publishes anything."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.origin import require_own_origin
from app.core.errors import InvalidRequestError, NotFoundError
from app.db.models import Campaign
from app.modules.creative.export import export
from app.modules.creative.figures import extras
from app.modules.creative.service import MAX_BATCH, Choice, CreativeService
from app.web.context import resolve_campaign

router = APIRouter(prefix="/creative", tags=["creative"], dependencies=[Depends(require_own_origin)])
Db = Annotated[Session, Depends(get_db)]
Language = Literal["de", "en"]
_KEY = r"^[a-z0-9_]{1,80}$"


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SingleRequest(_Body):
    persona: str = Field(pattern=_KEY)
    angle: str = Field(pattern=_KEY)
    hook: str = Field(pattern=_KEY)
    format: str = Field(pattern=_KEY)
    language: Language


class BatchRequest(_Body):
    count: int = Field(ge=1, le=MAX_BATCH)
    language: Language
    use_winners: bool = False


class DecisionRequest(_Body):
    approved: bool


class FiguresRequest(_Body):
    impressions: int = Field(ge=0, le=100_000_000)
    clicks: int = Field(ge=0)
    leads: int = Field(ge=0)
    is_simulated: bool
    spend: float | None = Field(default=None, ge=0, le=100_000_000, allow_inf_nan=False)
    qualified_leads: int | None = Field(default=None, ge=0)


class WinnerRequest(_Body):
    chosen: bool


class ExportRequest(_Body):
    batch: str = Field(pattern=r"^\d{8}-\d{6}(?:-\d{6})?$")


def _service(request: Request) -> CreativeService:
    return request.app.state.creative


def _campaign(request: Request, session: Session) -> Campaign:
    campaign = resolve_campaign(request, session)
    if campaign is None:
        raise InvalidRequestError("Create a campaign first")
    return campaign


def _own_asset(asset_id: int, request: Request, session: Session, service: CreativeService) -> None:
    asset = service.get(session, asset_id)
    if asset.brief.campaign_id != _campaign(request, session).id:
        raise NotFoundError(f"Creative {asset_id} was not found")


Service = Annotated[CreativeService, Depends(_service)]


@router.post("/assets", status_code=201)
def create(body: SingleRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    choice = Choice(body.persona, body.angle, body.hook, body.format)
    return {"id": service.create(session, _campaign(request, session), [choice], body.language)[0].id}


@router.post("/assets/{asset_id}/variations", status_code=201)
def variations(asset_id: int, request: Request, session: Db, service: Service) -> dict[str, Any]:
    _own_asset(asset_id, request, session, service)
    return {"batch": service.variations(session, _campaign(request, session), asset_id)}


@router.post("/batches", status_code=201)
def create_batch(body: BatchRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    return {"batch": service.create_batch(session, _campaign(request, session), body.count, body.language, body.use_winners)}


@router.post("/stop")
def stop(request: Request, session: Db, service: Service) -> dict[str, Any]:
    return {"stopped": service.stop(session, _campaign(request, session).id)}


@router.post("/assets/{asset_id}/retry")
def retry(asset_id: int, request: Request, session: Db, service: Service) -> dict[str, Any]:
    _own_asset(asset_id, request, session, service)
    service.retry(session, asset_id)
    return {"id": asset_id}


@router.post("/assets/{asset_id}/decision")
def decide(asset_id: int, body: DecisionRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    _own_asset(asset_id, request, session, service)
    service.decide(session, asset_id, body.approved)
    return {"id": asset_id}


@router.post("/assets/{asset_id}/figures")
def figures(asset_id: int, body: FiguresRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    _own_asset(asset_id, request, session, service)
    service.enter_figures(session, asset_id, body.impressions, body.clicks, body.leads, body.is_simulated, body.spend, body.qualified_leads)
    return {"id": asset_id}


@router.post("/assets/{asset_id}/winner")
def winner(asset_id: int, body: WinnerRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    _own_asset(asset_id, request, session, service)
    service.choose_winner(session, _campaign(request, session).id, asset_id, body.chosen)
    return {"id": asset_id}


@router.post("/sample-figures")
def sample_figures(request: Request, session: Db, service: Service) -> dict[str, Any]:
    return {"changed": service.sample_figures(session, _campaign(request, session).id)}


@router.post("/export")
def export_batch(body: ExportRequest, request: Request, session: Db, service: Service) -> dict[str, Any]:
    campaign = _campaign(request, session)
    assets = [a for a in service.assets(session, campaign.id) if a.brief.batch_key == body.batch]
    settings = request.app.state.settings
    target = settings.resolved_exports_dir / "creatives" / body.batch
    language = assets[0].brief.language if assets else "de"
    return {"count": export(service, assets, target, language, extras(session, assets)), "folder": str(target)}


@router.get("/assets/{asset_id}/files/{name}")
def file(asset_id: int, name: str, request: Request, session: Db, service: Service) -> FileResponse:
    _own_asset(asset_id, request, session, service)
    return FileResponse(service.file(session, asset_id, name), headers={"Cache-Control": "private, no-cache"})
