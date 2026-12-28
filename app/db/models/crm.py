from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime, utc_now
from app.db.models.enums import FollowUpTaskStatus, string_enum

if TYPE_CHECKING:
    from app.db.models.campaign import Campaign
    from app.db.models.company import Company, DecisionMaker
    from app.db.models.outreach import OutreachSequence


class CrmActivity(TimestampMixin, Base):
    __tablename__ = "crm_activities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    campaign_id: Mapped[int | None] = mapped_column(
        ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True, index=True
    )
    activity_type: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utc_now, index=True
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )

    company: Mapped["Company"] = relationship(back_populates="crm_activities")
    campaign: Mapped["Campaign | None"] = relationship(back_populates="crm_activities")


class FollowUpTask(TimestampMixin, Base):
    __tablename__ = "follow_up_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision_maker_id: Mapped[int | None] = mapped_column(
        ForeignKey("decision_makers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sequence_id: Mapped[int | None] = mapped_column(
        ForeignKey("outreach_sequences.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, index=True)
    status: Mapped[FollowUpTaskStatus] = mapped_column(
        string_enum(FollowUpTaskStatus),
        nullable=False,
        default=FollowUpTaskStatus.OPEN,
        server_default=FollowUpTaskStatus.OPEN.value,
        index=True,
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    company: Mapped["Company"] = relationship(back_populates="follow_up_tasks")
    decision_maker: Mapped["DecisionMaker | None"] = relationship(foreign_keys=[decision_maker_id])
    sequence: Mapped["OutreachSequence | None"] = relationship(foreign_keys=[sequence_id])
