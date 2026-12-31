from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, Integer, Numeric, String, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime
from app.db.models.enums import CampaignStatus, string_enum

if TYPE_CHECKING:
    from app.db.models.company import Company
    from app.db.models.creative import CreativeBrief
    from app.db.models.crm import CrmActivity
    from app.db.models.ops import AutomationRun, CostRecord
    from app.db.models.outreach import OutreachSequence
    from app.db.models.voice import VoiceCallSession


class Campaign(TimestampMixin, Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    city: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(80), nullable=False)
    radius_km: Mapped[int] = mapped_column(Integer, nullable=False)
    min_employees: Mapped[int] = mapped_column(Integer, nullable=False)
    target_qualified_leads: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    meal_price_min_eur: Mapped[float] = mapped_column(
        Numeric(10, 2, asdecimal=False), nullable=False
    )
    meal_price_max_eur: Mapped[float] = mapped_column(
        Numeric(10, 2, asdecimal=False), nullable=False
    )
    weekly_menu_dishes: Mapped[int] = mapped_column(Integer, nullable=False)
    target_industries: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    persona_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[CampaignStatus] = mapped_column(
        string_enum(CampaignStatus),
        nullable=False,
        default=CampaignStatus.DRAFT,
        server_default=CampaignStatus.DRAFT.value,
        index=True,
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    # Language that new outreach, calls, creatives and reports start with. The interface has its own.
    content_language: Mapped[str] = mapped_column(String(5), nullable=False, default="de", server_default="de")
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    config_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    companies: Mapped[list["Company"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    outreach_sequences: Mapped[list["OutreachSequence"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    crm_activities: Mapped[list["CrmActivity"]] = relationship(back_populates="campaign")
    voice_call_sessions: Mapped[list["VoiceCallSession"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    creative_briefs: Mapped[list["CreativeBrief"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    cost_records: Mapped[list["CostRecord"]] = relationship(back_populates="campaign")
    automation_runs: Mapped[list["AutomationRun"]] = relationship(back_populates="campaign")
