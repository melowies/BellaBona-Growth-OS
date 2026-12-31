from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime, utc_now
from app.db.models.enums import (
    ConfidenceLevel,
    ExtractionMethod,
    VerificationStatus,
    string_enum,
)

if TYPE_CHECKING:
    from app.db.models.company import Company, CompanyLocation


class ResearchEvidence(TimestampMixin, Base):
    __tablename__ = "research_evidence"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "fingerprint", name="uq_research_evidence_company_fingerprint"
        ),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="confidence_score_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("company_locations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    field_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    value_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        string_enum(VerificationStatus),
        nullable=False,
        default=VerificationStatus.UNKNOWN,
        server_default=VerificationStatus.UNKNOWN.value,
        index=True,
    )
    extraction_method: Mapped[ExtractionMethod] = mapped_column(
        string_enum(ExtractionMethod),
        nullable=False,
        default=ExtractionMethod.MANUAL,
        server_default=ExtractionMethod.MANUAL.value,
    )
    confidence_level: Mapped[ConfidenceLevel | None] = mapped_column(
        string_enum(ConfidenceLevel), nullable=True
    )
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    company: Mapped["Company"] = relationship(back_populates="research_evidence")
    location: Mapped["CompanyLocation | None"] = relationship(back_populates="research_evidence")


class BuyingSignal(TimestampMixin, Base):
    __tablename__ = "buying_signals"
    __table_args__ = (
        UniqueConstraint("company_id", "fingerprint", name="uq_buying_signals_company_fingerprint"),
        CheckConstraint("strength >= 1 AND strength <= 5", name="strength_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_evidence.id", ondelete="SET NULL"), nullable=True, index=True
    )
    signal_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    strength: Mapped[int] = mapped_column(Integer, nullable=False)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        string_enum(VerificationStatus),
        nullable=False,
        default=VerificationStatus.UNKNOWN,
        server_default=VerificationStatus.UNKNOWN.value,
        index=True,
    )
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    company: Mapped["Company"] = relationship(back_populates="buying_signals")
    evidence: Mapped["ResearchEvidence | None"] = relationship(foreign_keys=[evidence_id])
