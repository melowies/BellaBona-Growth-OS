from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config_loader import (
    AppConfig,
    campaign_defaults_for_city,
    config_for_settings,
    load_config,
    select_city,
)
from app.db.base import utc_now
from app.db.migrations import run_migrations
from app.db.models import Campaign
from app.db.models.enums import CampaignStatus
from app.db.session import create_engine_from_settings, create_session_factory
from app.settings import Settings, get_settings


@dataclass(frozen=True)
class InitDbResult:
    schema_version: int
    campaign_id: int
    campaign_name: str
    campaign_created: bool


def build_default_campaign_payload(config: AppConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    defaults = campaign_defaults_for_city(config)
    city = select_city(config, defaults["city"])
    snapshot = {
        "campaign_defaults": defaults,
        "city": city.model_dump(),
        "offer": config.offer.model_dump(),
    }
    return defaults, snapshot


def _find_existing_default_campaign(session: Session, name: str) -> Campaign | None:
    return session.scalar(
        select(Campaign)
        .where(or_(Campaign.is_default.is_(True), Campaign.name == name))
        .order_by(Campaign.is_default.desc(), Campaign.id.asc())
        .limit(1)
    )


def seed_default_campaign(session: Session, config: AppConfig | None = None) -> tuple[Campaign, bool]:
    """Idempotently seed the default configuration campaign; never seeds companies or metrics."""
    resolved_config = config or load_config()
    defaults, snapshot = build_default_campaign_payload(resolved_config)

    existing = _find_existing_default_campaign(session, defaults["name"])
    if existing is not None:
        return existing, False

    started_at = utc_now()
    campaign = Campaign(
        name=defaults["name"],
        city=defaults["city"],
        country=defaults["country"],
        radius_km=defaults["search_radius_km"],
        min_employees=defaults["min_employees"],
        target_qualified_leads=defaults["target_qualified_leads"],
        duration_days=defaults["duration_days"],
        meal_price_min_eur=defaults["meal_price_min_eur"],
        meal_price_max_eur=defaults["meal_price_max_eur"],
        weekly_menu_dishes=defaults["weekly_menu_dishes"],
        target_industries=list(defaults["target_industries"]),
        persona_keys=list(defaults["persona_keys"]),
        status=CampaignStatus.ACTIVE,
        is_default=True,
        started_at=started_at,
        ends_at=started_at + timedelta(days=defaults["duration_days"]),
        config_snapshot=snapshot,
    )
    session.add(campaign)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = _find_existing_default_campaign(session, defaults["name"])
        if existing is not None:
            return existing, False
        raise
    session.refresh(campaign)
    return campaign, True


def migrate_db(settings: Settings | None = None) -> int:
    resolved_settings = settings or get_settings()
    engine = create_engine_from_settings(resolved_settings)
    try:
        return run_migrations(engine)
    finally:
        engine.dispose()


def init_db(
    settings: Settings | None = None,
    *,
    config: AppConfig | None = None,
) -> InitDbResult:
    resolved_settings = settings or get_settings()
    resolved_config = config or config_for_settings(resolved_settings)
    engine = create_engine_from_settings(resolved_settings)
    try:
        schema_version = run_migrations(engine)
        session_factory = create_session_factory(engine)
        with session_factory() as session:
            campaign, created = seed_default_campaign(session, resolved_config)
            return InitDbResult(
                schema_version=schema_version,
                campaign_id=campaign.id,
                campaign_name=campaign.name,
                campaign_created=created,
            )
    finally:
        engine.dispose()
