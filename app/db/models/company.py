from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UTCDateTime
from app.db.models.enums import (
    CanteenStatus,
    DecisionMakerRelevance,
    PipelineStage,
    VerificationStatus,
    string_enum,
)

if TYPE_CHECKING:
    from app.db.models.campaign import Campaign
    from app.db.models.crm import CrmActivity, FollowUpTask
    from app.db.models.evidence import BuyingSignal, ResearchEvidence
    from app.db.models.ops import CostRecord
    from app.db.models.outreach import OutreachSequence
    from app.db.models.scoring import LeadScore
    from app.db.models.voice import VoiceCallSession

LEGAL_SUFFIXES: frozenset[str] = frozenset({"gmbh", "ag", "kg", "ug", "mbh", "co", "se", "ev"})
_NON_WORD = re.compile(r"[^0-9a-zäöüß]+")


def _normalize_tokens(value: str | None) -> list[str]:
    if not value:
        return []
    return [
        token
        for token in _NON_WORD.sub(" ", value.lower()).split()
        if token and token != "&"
    ]


def normalize_company_name(name: str) -> str:
    tokens = _normalize_tokens(name)
    trimmed = list(tokens)
    while trimmed and trimmed[-1] in LEGAL_SUFFIXES:
        trimmed.pop()
    return " ".join(trimmed or tokens)


def _normalize_text(value: str | None) -> str:
    return " ".join(_normalize_tokens(value))


def company_dedupe_key(name: str, city: str) -> str:
    return f"{normalize_company_name(name)}|{_normalize_text(city)}"


def location_dedupe_key(street: str | None, postal_code: str | None, city: str | None) -> str:
    return f"{_normalize_text(street)}|{_normalize_text(postal_code)}|{_normalize_text(city)}"


def decision_maker_dedupe_key(full_name: str, role: str | None) -> str:
    return f"{_normalize_text(full_name)}|{_normalize_text(role)}"


class Company(TimestampMixin, Base):
    __tablename__ = "companies"
    __table_args__ = (
        UniqueConstraint("campaign_id", "dedupe_key", name="uq_companies_campaign_dedupe"),
        CheckConstraint(
            "company_wide_employee_count IS NULL OR company_wide_employee_count >= 0",
            name="company_wide_employee_count_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    legal_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    industry: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    street: Mapped[str | None] = mapped_column(String(200), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    city: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    country: Mapped[str] = mapped_column(String(80), nullable=False)
    company_wide_employee_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    canteen_status: Mapped[CanteenStatus] = mapped_column(
        string_enum(CanteenStatus),
        nullable=False,
        default=CanteenStatus.UNKNOWN,
        server_default=CanteenStatus.UNKNOWN.value,
    )
    pipeline_stage: Mapped[PipelineStage] = mapped_column(
        string_enum(PipelineStage),
        nullable=False,
        default=PipelineStage.DISCOVERED,
        server_default=PipelineStage.DISCOVERED.value,
        index=True,
    )
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    verification_status: Mapped[VerificationStatus] = mapped_column(
        string_enum(VerificationStatus),
        nullable=False,
        default=VerificationStatus.UNKNOWN,
        server_default=VerificationStatus.UNKNOWN.value,
        index=True,
    )
    qualified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # Phase 3 discovery fields. All nullable: manually created companies simply leave them empty.
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    business_category: Mapped[str | None] = mapped_column(String(200), nullable=True)
    group_key: Mapped[str | None] = mapped_column(String(300), nullable=True, index=True)
    discovery_source: Mapped[str | None] = mapped_column(String(60), nullable=True)
    discovered_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    discovery_status: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    exclusion_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    research_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    employee_info: Mapped[str | None] = mapped_column(String(300), nullable=True)
    first_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Phase 3.5: classification provenance. The original automatic result is never lost to a manual edit.
    industry_confidence: Mapped[str | None] = mapped_column(String(10), nullable=True)
    industry_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    industry_original: Mapped[str | None] = mapped_column(String(80), nullable=True)
    industry_manual: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    exclusion_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    restored_manually: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    campaign: Mapped["Campaign"] = relationship(back_populates="companies")
    locations: Mapped[list["CompanyLocation"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    decision_makers: Mapped[list["DecisionMaker"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    research_evidence: Mapped[list["ResearchEvidence"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    buying_signals: Mapped[list["BuyingSignal"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    lead_score: Mapped["LeadScore | None"] = relationship(
        back_populates="company", uselist=False, cascade="all, delete-orphan"
    )
    outreach_sequences: Mapped[list["OutreachSequence"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    crm_activities: Mapped[list["CrmActivity"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    follow_up_tasks: Mapped[list["FollowUpTask"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    voice_call_sessions: Mapped[list["VoiceCallSession"]] = relationship(
        back_populates="company", cascade="all, delete-orphan"
    )
    cost_records: Mapped[list["CostRecord"]] = relationship(back_populates="company")


class CompanyLocation(TimestampMixin, Base):
    __tablename__ = "company_locations"
    __table_args__ = (
        UniqueConstraint("company_id", "dedupe_key", name="uq_company_locations_company_dedupe"),
        CheckConstraint(
            "location_employee_count IS NULL OR location_employee_count >= 0",
            name="location_employee_count_non_negative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    street: Mapped[str | None] = mapped_column(String(200), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    country: Mapped[str | None] = mapped_column(String(80), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_employee_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    canteen_status: Mapped[CanteenStatus] = mapped_column(
        string_enum(CanteenStatus),
        nullable=False,
        default=CanteenStatus.UNKNOWN,
        server_default=CanteenStatus.UNKNOWN.value,
    )
    is_headquarters: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    coordinate_quality: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # confirmed | address_match | coordinates_only | approximate | none
    location_confidence: Mapped[str | None] = mapped_column(String(20), nullable=True)
    location_note: Mapped[str | None] = mapped_column(String(200), nullable=True)

    company: Mapped["Company"] = relationship(back_populates="locations")
    research_evidence: Mapped[list["ResearchEvidence"]] = relationship(back_populates="location")


class DecisionMaker(TimestampMixin, Base):
    __tablename__ = "decision_makers"
    __table_args__ = (
        UniqueConstraint("company_id", "dedupe_key", name="uq_decision_makers_company_dedupe"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str | None] = mapped_column(String(200), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_purchasing_decision_maker: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    relevance: Mapped[DecisionMakerRelevance] = mapped_column(
        string_enum(DecisionMakerRelevance),
        nullable=False,
        default=DecisionMakerRelevance.UNKNOWN,
        server_default=DecisionMakerRelevance.UNKNOWN.value,
    )
    verification_status: Mapped[VerificationStatus] = mapped_column(
        string_enum(VerificationStatus),
        nullable=False,
        default=VerificationStatus.UNKNOWN,
        server_default=VerificationStatus.UNKNOWN.value,
    )
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_evidence.id", ondelete="SET NULL"), nullable=True, index=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(300), nullable=False)

    company: Mapped["Company"] = relationship(back_populates="decision_makers")
    evidence: Mapped["ResearchEvidence | None"] = relationship(foreign_keys=[evidence_id])
