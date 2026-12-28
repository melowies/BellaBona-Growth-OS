from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.core.config_loader import AppConfig, campaign_defaults_for_city
from app.modules.capabilities.service import build_capabilities, build_simulation
from app.modules.dashboard.service import build_summary
from app.settings import Settings

router = APIRouter()


@router.get("/health", tags=["health"])
def health(request: Request, settings: Settings = Depends(get_settings_dep)) -> dict[str, Any]:
    try:
        with request.app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db = "ok"
    except Exception:
        db = "error"
    return {
        "status": "ok" if db == "ok" else "degraded",
        "db": db,
        "version": __version__,
        "environment": settings.app_env,
        "simulation_mode": settings.simulation_mode,
        "time": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/capabilities", tags=["system"])
def capabilities(
    settings: Settings = Depends(get_settings_dep), config: AppConfig = Depends(get_config_dep)
) -> dict[str, Any]:
    return build_capabilities(settings, config)


@router.get("/simulation", tags=["system"])
def simulation(settings: Settings = Depends(get_settings_dep)) -> dict[str, Any]:
    return build_simulation(settings)


@router.get("/config/campaign", tags=["config"])
def config_campaign(config: AppConfig = Depends(get_config_dep)) -> dict[str, Any]:
    return campaign_defaults_for_city(config)


@router.get("/config/cities", tags=["config"])
def config_cities(config: AppConfig = Depends(get_config_dep)) -> dict[str, Any]:
    return {
        "default_city": config.cities.default_city,
        "cities": [c.model_dump() for c in config.cities.cities],
    }


@router.get("/dashboard/summary", tags=["dashboard"])
def dashboard_summary(
    campaign_id: int | None = None, session: Session = Depends(get_db)
) -> dict[str, Any]:
    return build_summary(session, campaign_id)
