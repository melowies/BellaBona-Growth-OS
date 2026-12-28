from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db.models import normalize_company_name
from app.db.models.enums import (
    CanteenStatus,
    ConfidenceLevel,
    DecisionMakerRelevance,
    ExtractionMethod,
    PipelineStage,
    VerificationStatus,
)

from app.discovery.headcount import ESTIMATION_METHODS


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CampaignCreate(RequestModel):
    city: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    min_employees: int | None = Field(default=None, gt=0)
    target_qualified_leads: int | None = Field(default=None, gt=0)
    duration_days: int | None = Field(default=None, gt=0)
    meal_price_min_eur: float | None = Field(default=None, gt=0)
    meal_price_max_eur: float | None = Field(default=None, gt=0)
    weekly_menu_dishes: int | None = Field(default=None, gt=0)
    target_industries: list[str] | None = Field(default=None, min_length=1)
    persona_keys: list[str] | None = Field(default=None, min_length=1)


class CampaignRead(ORMModel):
    id: int
    name: str
    city: str
    country: str
    radius_km: int
    min_employees: int
    target_qualified_leads: int
    duration_days: int
    meal_price_min_eur: float
    meal_price_max_eur: float
    weekly_menu_dishes: int
    target_industries: list[str]
    persona_keys: list[str]
    status: str
    is_default: bool
    started_at: datetime | None = None
    ends_at: datetime | None = None
    created_at: datetime


class CompanyCreate(RequestModel):
    campaign_id: int
    name: str = Field(min_length=1, max_length=200)
    industry: str = Field(min_length=1, max_length=80)
    city: str = Field(min_length=1, max_length=80)
    country: str | None = Field(default=None, max_length=80)
    legal_name: str | None = Field(default=None, max_length=200)
    website: str | None = Field(default=None, max_length=500)
    street: str | None = Field(default=None, max_length=200)
    postal_code: str | None = Field(default=None, max_length=20)
    company_wide_employee_count: int | None = Field(default=None, ge=0)
    canteen_status: CanteenStatus = CanteenStatus.UNKNOWN
    source_url: str | None = Field(default=None, max_length=500)
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN

    @field_validator("name")
    @classmethod
    def _name_must_be_identifiable(cls, value: str) -> str:
        # Names that normalise to nothing would all share one dedupe key.
        if not normalize_company_name(value):
            raise ValueError("name must contain letters or digits")
        return value


class LocationRead(ORMModel):
    id: int
    label: str
    street: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    location_employee_count: int | None = None
    canteen_status: CanteenStatus
    is_headquarters: bool


class DecisionMakerRead(ORMModel):
    id: int
    full_name: str
    role: str | None = None
    email: str | None = None
    phone: str | None = None
    linkedin_url: str | None = None
    is_purchasing_decision_maker: bool
    relevance: DecisionMakerRelevance
    verification_status: VerificationStatus
    evidence_id: int | None = None


class EvidenceCreate(RequestModel):
    field_name: str = Field(min_length=1, max_length=120)
    source_url: str = Field(min_length=1, max_length=1000)
    excerpt: str = Field(min_length=1)
    value_text: str | None = None
    location_id: int | None = None
    retrieved_at: datetime | None = None
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN
    extraction_method: ExtractionMethod = ExtractionMethod.MANUAL
    confidence_level: ConfidenceLevel | None = None
    confidence_score: float | None = Field(default=None, ge=0, le=1)
    estimation_method: str | None = None  # how an estimated headcount was made; see ESTIMATION_METHODS

    @field_validator("estimation_method")
    @classmethod
    def _method_is_documented(cls, value: str | None) -> str | None:
        if value is not None and value not in ESTIMATION_METHODS:
            raise ValueError(f"unknown estimation method; documented methods: {', '.join(ESTIMATION_METHODS)}")
        return value

    @model_validator(mode="after")
    def _simulation_is_labelled(self) -> EvidenceCreate:
        if (
            self.extraction_method == ExtractionMethod.SIMULATION
            and self.verification_status != VerificationStatus.SIMULATED
        ):
            raise ValueError("evidence extracted by simulation must have status 'simulated'")
        return self


class EvidenceRead(ORMModel):
    id: int
    company_id: int
    location_id: int | None = None
    field_name: str
    value_text: str | None = None
    source_url: str
    excerpt: str
    retrieved_at: datetime
    verification_status: VerificationStatus
    extraction_method: ExtractionMethod
    confidence_level: ConfidenceLevel | None = None
    confidence_score: float | None = None
    fingerprint: str


class SignalRead(ORMModel):
    id: int
    signal_type: str
    title: str
    description: str | None = None
    strength: int
    verification_status: VerificationStatus
    detected_at: datetime
    evidence_id: int | None = None


class LeadScoreRead(ORMModel):
    score: float
    tier: str
    scoring_version: str
    is_simulated: bool


class CompanyRead(ORMModel):
    id: int
    campaign_id: int
    name: str
    legal_name: str | None = None
    website: str | None = None
    industry: str
    street: str | None = None
    postal_code: str | None = None
    city: str
    country: str
    company_wide_employee_count: int | None = None
    canteen_status: CanteenStatus
    pipeline_stage: PipelineStage
    discovery_status: str | None = None
    exclusion_reason: str | None = None
    is_simulated: bool
    source_url: str | None = None
    verification_status: VerificationStatus
    qualified_at: datetime | None = None
    created_at: datetime


class CompanyDetail(CompanyRead):
    locations: list[LocationRead] = []
    decision_makers: list[DecisionMakerRead] = []
    research_evidence: list[EvidenceRead] = []
    buying_signals: list[SignalRead] = []
    lead_score: LeadScoreRead | None = None
    qualification: dict[str, Any] | None = None
