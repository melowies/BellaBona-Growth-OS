from __future__ import annotations

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.db.models.enums import InboundLeadStatus, string_enum


class InboundLead(TimestampMixin, Base):
    __tablename__ = "inbound_leads"
    __table_args__ = (
        CheckConstraint(
            "employees_estimate IS NULL OR employees_estimate >= 0",
            name="employees_estimate_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    employees_estimate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(80), nullable=False)
    consent_given: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    status: Mapped[InboundLeadStatus] = mapped_column(
        string_enum(InboundLeadStatus),
        nullable=False,
        default=InboundLeadStatus.NEW,
        server_default=InboundLeadStatus.NEW.value,
        index=True,
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # The id of the entry in the public form, so that fetching it twice creates one lead.
    external_id: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True, index=True)
