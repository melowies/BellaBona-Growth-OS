from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Integer, String, Text, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime
from app.db.models.enums import VoiceCallOutcome, VoiceSessionStatus, string_enum

if TYPE_CHECKING:
    from app.db.models.campaign import Campaign
    from app.db.models.company import Company, DecisionMaker


class VoiceCallSession(TimestampMixin, Base):
    __tablename__ = "voice_call_sessions"
    __table_args__ = (
        CheckConstraint(
            "duration_seconds IS NULL OR duration_seconds >= 0",
            name="duration_seconds_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision_maker_id: Mapped[int | None] = mapped_column(
        ForeignKey("decision_makers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[VoiceSessionStatus] = mapped_column(
        string_enum(VoiceSessionStatus),
        nullable=False,
        default=VoiceSessionStatus.PENDING,
        server_default=VoiceSessionStatus.PENDING.value,
        index=True,
    )
    outcome: Mapped[VoiceCallOutcome] = mapped_column(
        string_enum(VoiceCallOutcome),
        nullable=False,
        default=VoiceCallOutcome.PENDING,
        server_default=VoiceCallOutcome.PENDING.value,
        index=True,
    )
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transcript: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true(), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    recording_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    language: Mapped[str | None] = mapped_column(String(10), nullable=True)

    company: Mapped["Company"] = relationship(back_populates="voice_call_sessions")
    campaign: Mapped["Campaign"] = relationship(back_populates="voice_call_sessions")
    decision_maker: Mapped["DecisionMaker | None"] = relationship(foreign_keys=[decision_maker_id])
