from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime
from app.db.models.enums import (
    ApprovalStatus,
    OutreachMessageStatus,
    OutreachSequenceStatus,
    string_enum,
)

if TYPE_CHECKING:
    from app.db.models.campaign import Campaign
    from app.db.models.company import Company, DecisionMaker


class OutreachSequence(TimestampMixin, Base):
    __tablename__ = "outreach_sequences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision_maker_id: Mapped[int | None] = mapped_column(
        ForeignKey("decision_makers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    persona_key: Mapped[str] = mapped_column(String(80), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[OutreachSequenceStatus] = mapped_column(
        string_enum(OutreachSequenceStatus),
        nullable=False,
        default=OutreachSequenceStatus.DRAFT,
        server_default=OutreachSequenceStatus.DRAFT.value,
        index=True,
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )

    campaign: Mapped["Campaign"] = relationship(back_populates="outreach_sequences")
    company: Mapped["Company"] = relationship(back_populates="outreach_sequences")
    decision_maker: Mapped["DecisionMaker | None"] = relationship(foreign_keys=[decision_maker_id])
    messages: Mapped[list["OutreachMessage"]] = relationship(
        back_populates="sequence",
        cascade="all, delete-orphan",
        order_by="OutreachMessage.step_number",
    )


class OutreachMessage(TimestampMixin, Base):
    __tablename__ = "outreach_messages"
    __table_args__ = (
        UniqueConstraint(
            "sequence_id",
            "channel",
            "step_number",
            name="uq_outreach_messages_sequence_channel_step",
        ),
        CheckConstraint("step_number >= 1", name="step_number_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sequence_id: Mapped[int] = mapped_column(
        ForeignKey("outreach_sequences.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_number: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(
        String(10), nullable=False, default="de", server_default="de"
    )
    status: Mapped[OutreachMessageStatus] = mapped_column(
        string_enum(OutreachMessageStatus),
        nullable=False,
        default=OutreachMessageStatus.DRAFT,
        server_default=OutreachMessageStatus.DRAFT.value,
        index=True,
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )

    sequence: Mapped["OutreachSequence"] = relationship(back_populates="messages")
    approvals: Mapped[list["HumanApproval"]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )


class HumanApproval(TimestampMixin, Base):
    __tablename__ = "human_approvals"
    __table_args__ = (
        Index("ix_human_approvals_entity", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("outreach_messages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    status: Mapped[ApprovalStatus] = mapped_column(
        string_enum(ApprovalStatus),
        nullable=False,
        default=ApprovalStatus.PENDING,
        server_default=ApprovalStatus.PENDING.value,
        index=True,
    )
    reviewed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    message: Mapped["OutreachMessage | None"] = relationship(back_populates="approvals")
