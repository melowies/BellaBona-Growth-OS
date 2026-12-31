from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config_loader import AppConfig, campaign_defaults_for_city, select_city
from app.core.errors import DuplicateEntityError, NotFoundError
from app.db.base import utc_now
from app.db.models import Campaign
from app.db.models.enums import CampaignStatus

_OVERRIDABLE = (
    "name",
    "min_employees",
    "target_qualified_leads",
    "duration_days",
    "meal_price_min_eur",
    "meal_price_max_eur",
    "weekly_menu_dishes",
    "target_industries",
    "persona_keys",
)


def create_campaign(
    session: Session,
    config: AppConfig,
    *,
    city_key: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> Campaign:
    """Create a campaign from city config defaults plus explicit (non-None) overrides."""
    city = select_city(config, city_key)  # raises on unknown city
    defaults = campaign_defaults_for_city(config, city.key)
    values = dict(defaults)
    for key, value in (overrides or {}).items():
        if key in _OVERRIDABLE and value is not None:
            values[key] = value
    for industry_key in values["target_industries"]:
        config.industries.get_industry(industry_key)
    for persona_key in values["persona_keys"]:
        config.personas.get_persona(persona_key)
    if values["meal_price_max_eur"] < values["meal_price_min_eur"]:
        raise ValueError("meal_price_max_eur must be >= meal_price_min_eur")

    if session.scalar(select(Campaign.id).where(Campaign.name == values["name"])) is not None:
        raise DuplicateEntityError(f"Campaign '{values['name']}' already exists")

    started_at = utc_now()
    campaign = Campaign(
        name=values["name"],
        city=city.key,
        country=city.country,
        radius_km=city.search_radius_km,
        min_employees=values["min_employees"],
        target_qualified_leads=values["target_qualified_leads"],
        duration_days=values["duration_days"],
        meal_price_min_eur=values["meal_price_min_eur"],
        meal_price_max_eur=values["meal_price_max_eur"],
        weekly_menu_dishes=values["weekly_menu_dishes"],
        target_industries=list(values["target_industries"]),
        persona_keys=list(values["persona_keys"]),
        status=CampaignStatus.ACTIVE,
        is_default=False,
        started_at=started_at,
        ends_at=started_at + timedelta(days=values["duration_days"]),
        config_snapshot={
            "campaign_defaults": defaults,
            "overrides": {k: v for k, v in (overrides or {}).items() if k in _OVERRIDABLE and v is not None},
            "city": city.model_dump(),
            "offer": config.offer.model_dump(),
        },
    )
    session.add(campaign)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise DuplicateEntityError(f"Campaign '{values['name']}' already exists") from exc
    return campaign


def list_campaigns(session: Session) -> list[Campaign]:
    return list(session.scalars(select(Campaign).order_by(Campaign.id)))


def get_campaign(session: Session, campaign_id: int) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise NotFoundError(f"Campaign {campaign_id} not found")
    return campaign


def get_default_campaign(session: Session) -> Campaign | None:
    return session.scalar(
        select(Campaign).order_by(Campaign.is_default.desc(), Campaign.id.asc()).limit(1)
    )
