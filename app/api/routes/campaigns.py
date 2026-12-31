from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_config_dep, get_db
from app.api.schemas import CampaignCreate, CampaignRead
from app.core.config_loader import AppConfig
from app.core.errors import ConfigurationError
from app.modules.campaigns import service

router = APIRouter(prefix="/campaigns", tags=["campaigns"])


@router.post("", response_model=CampaignRead, status_code=status.HTTP_201_CREATED)
def create_campaign(
    payload: CampaignCreate,
    session: Session = Depends(get_db),
    config: AppConfig = Depends(get_config_dep),
) -> object:
    data = payload.model_dump()
    city = data.pop("city")
    try:
        campaign = service.create_campaign(session, config, city_key=city, overrides=data)
    except (ValueError, ConfigurationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    session.commit()  # get_db commits only after the response is sent
    return campaign


@router.get("", response_model=list[CampaignRead])
def list_campaigns(session: Session = Depends(get_db)) -> object:
    return service.list_campaigns(session)


@router.get("/{campaign_id}", response_model=CampaignRead)
def get_campaign(campaign_id: int, session: Session = Depends(get_db)) -> object:
    return service.get_campaign(session, campaign_id)
