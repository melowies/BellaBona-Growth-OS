from __future__ import annotations

import hashlib
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.errors import DuplicateEntityError, NotFoundError
from app.db.base import utc_now
from app.db.models import (
    BuyingSignal,
    Company,
    CompanyLocation,
    DecisionMaker,
    ResearchEvidence,
    company_dedupe_key,
    decision_maker_dedupe_key,
    location_dedupe_key,
)
from app.db.models.enums import (
    CanteenStatus,
    ConfidenceLevel,
    DecisionMakerRelevance,
    ExtractionMethod,
    PipelineStage,
    VerificationStatus,
)
from app.modules.campaigns.service import get_campaign
from app.discovery import headcount
from app.discovery.status import refresh_company_status
from app.modules.qualification.service import apply_qualification

_WS = re.compile(r"\s+")
_EXECUTIVE_TITLE = re.compile(
    r"gesch(?:ä|ae)ftsf(?:ü|ue)hr|vorstand|managing director|\bchief\b|\bc[efot]o\b",
    re.IGNORECASE,
)


def _norm(value: str | None) -> str:
    return _WS.sub(" ", (value or "").strip().lower())


def evidence_fingerprint(company_id: int, field_name: str, source_url: str, excerpt: str) -> str:
    raw = "|".join([str(company_id), _norm(field_name), _norm(source_url), _norm(excerpt)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def signal_fingerprint(company_id: int, signal_type: str, title: str) -> str:
    raw = "|".join([str(company_id), _norm(signal_type), _norm(title)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _flush_or_duplicate(session: Session, message: str) -> None:
    """Turn a unique-key race that slipped past the pre-check into a 409."""
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise DuplicateEntityError(message) from exc


def _require_own_evidence(session: Session, company_id: int, evidence_id: int | None) -> None:
    if evidence_id is None:
        return
    evidence = session.get(ResearchEvidence, evidence_id)
    if evidence is None or evidence.company_id != company_id:
        raise NotFoundError(f"Evidence {evidence_id} not found for company {company_id}")


def _default_relevance(role: str | None, is_buyer: bool) -> DecisionMakerRelevance:
    if is_buyer:
        return DecisionMakerRelevance.PURCHASING_DECISION_MAKER
    if role and _EXECUTIVE_TITLE.search(role):
        return DecisionMakerRelevance.EXECUTIVE_NOT_VERIFIED_BUYER
    return DecisionMakerRelevance.UNKNOWN


def _eager_options():
    return (
        selectinload(Company.locations),
        selectinload(Company.decision_makers),
        selectinload(Company.research_evidence),
        selectinload(Company.buying_signals),
        selectinload(Company.lead_score),
    )


def get_company(session: Session, company_id: int) -> Company:
    company = session.scalar(
        select(Company).where(Company.id == company_id).options(*_eager_options())
    )
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    return company


def list_companies(
    session: Session,
    *,
    campaign_id: int | None = None,
    stage: PipelineStage | None = None,
) -> list[Company]:
    stmt = select(Company).order_by(Company.id)
    if campaign_id is not None:
        stmt = stmt.where(Company.campaign_id == campaign_id)
    if stage is not None:
        stmt = stmt.where(Company.pipeline_stage == stage)
    return list(session.scalars(stmt))


def create_company(
    session: Session,
    *,
    campaign_id: int,
    name: str,
    industry: str,
    city: str,
    country: str | None = None,
    simulation_mode: bool = True,
    legal_name: str | None = None,
    website: str | None = None,
    street: str | None = None,
    postal_code: str | None = None,
    company_wide_employee_count: int | None = None,
    canteen_status: CanteenStatus = CanteenStatus.UNKNOWN,
    source_url: str | None = None,
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN,
) -> Company:
    campaign = get_campaign(session, campaign_id)
    key = company_dedupe_key(name, city)
    if session.scalar(
        select(Company.id).where(Company.campaign_id == campaign_id, Company.dedupe_key == key)
    ) is not None:
        raise DuplicateEntityError(f"Company '{name}' already exists in campaign {campaign_id}")
    company = Company(
        campaign_id=campaign_id,
        name=name.strip(),
        legal_name=legal_name,
        website=website,
        industry=industry.strip().lower(),
        street=street,
        postal_code=postal_code,
        city=city.strip(),
        country=country or campaign.country,
        company_wide_employee_count=company_wide_employee_count,
        canteen_status=canteen_status,
        pipeline_stage=PipelineStage.DISCOVERED,
        dedupe_key=key,
        is_simulated=simulation_mode,
        source_url=source_url,
        verification_status=verification_status,
    )
    session.add(company)
    _flush_or_duplicate(session, f"Company '{name}' already exists in campaign {campaign_id}")
    return get_company(session, company.id)


def add_location(
    session: Session,
    company_id: int,
    *,
    label: str,
    street: str | None = None,
    postal_code: str | None = None,
    city: str | None = None,
    country: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    location_employee_count: int | None = None,
    canteen_status: CanteenStatus = CanteenStatus.UNKNOWN,
    is_headquarters: bool = False,
) -> CompanyLocation:
    company = get_company(session, company_id)
    key = location_dedupe_key(street, postal_code, city)
    if any(loc.dedupe_key == key for loc in company.locations):
        raise DuplicateEntityError("Location already exists for this company")
    location = CompanyLocation(
        company_id=company_id,
        label=label,
        street=street,
        postal_code=postal_code,
        city=city,
        country=country,
        latitude=latitude,
        longitude=longitude,
        location_employee_count=location_employee_count,
        canteen_status=canteen_status,
        is_headquarters=is_headquarters,
        dedupe_key=key,
    )
    session.add(location)
    _flush_or_duplicate(session, "Location already exists for this company")
    session.expire(company, ["locations"])
    refresh_company_status(session, company)
    return location


def add_decision_maker(
    session: Session,
    company_id: int,
    *,
    full_name: str,
    role: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    linkedin_url: str | None = None,
    is_purchasing_decision_maker: bool = False,
    relevance: DecisionMakerRelevance | None = None,
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN,
    evidence_id: int | None = None,
) -> DecisionMaker:
    company = get_company(session, company_id)
    _require_own_evidence(session, company_id, evidence_id)
    key = decision_maker_dedupe_key(full_name, role)
    if any(dm.dedupe_key == key for dm in company.decision_makers):
        raise DuplicateEntityError("Decision maker already exists for this company")
    if relevance is None:
        relevance = _default_relevance(role, is_purchasing_decision_maker)
    dm = DecisionMaker(
        company_id=company_id,
        full_name=full_name.strip(),
        role=role,
        email=email,
        phone=phone,
        linkedin_url=linkedin_url,
        is_purchasing_decision_maker=is_purchasing_decision_maker,
        relevance=relevance,
        verification_status=verification_status,
        evidence_id=evidence_id,
        dedupe_key=key,
    )
    session.add(dm)
    _flush_or_duplicate(session, "Decision maker already exists for this company")
    session.expire(company, ["decision_makers"])
    apply_qualification(session, company, company.campaign)
    return dm


def _record_site_headcount(company: Company, evidence: ResearchEvidence) -> None:
    """Show a checked site headcount on the site it names, as discovery does. An existing figure is never replaced."""
    if (company.discovery_status is None or evidence.location_id is None or not (evidence.value_text or "").isdigit()
            or evidence.extraction_method == ExtractionMethod.SIMULATION
            or not headcount.is_site_count(evidence) or not headcount.judge(evidence).usable):
        return
    location = next(loc for loc in company.locations if loc.id == evidence.location_id)
    if location.location_employee_count is None:
        location.location_employee_count = int(evidence.value_text)


def add_evidence(
    session: Session,
    company_id: int,
    *,
    field_name: str,
    source_url: str,
    excerpt: str,
    value_text: str | None = None,
    location_id: int | None = None,
    retrieved_at: datetime | None = None,
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN,
    extraction_method: ExtractionMethod = ExtractionMethod.MANUAL,
    confidence_level: ConfidenceLevel | None = None,
    confidence_score: float | None = None,
    estimation_method: str | None = None,
) -> ResearchEvidence:
    """`estimation_method` names how an estimate was made (headcount.ESTIMATION_METHODS); it is kept in the excerpt."""
    company = get_company(session, company_id)
    if estimation_method is not None:
        excerpt = headcount.with_method(excerpt, estimation_method)
    if location_id is not None and all(loc.id != location_id for loc in company.locations):
        raise NotFoundError(f"Location {location_id} not found for company {company_id}")
    fingerprint = evidence_fingerprint(company_id, field_name, source_url, excerpt)
    if session.scalar(
        select(ResearchEvidence.id).where(
            ResearchEvidence.company_id == company_id,
            ResearchEvidence.fingerprint == fingerprint,
        )
    ) is not None:
        raise DuplicateEntityError("Evidence with the same field, source and excerpt already exists")
    evidence = ResearchEvidence(
        company_id=company_id,
        location_id=location_id,
        field_name=field_name,
        value_text=value_text,
        source_url=source_url,
        excerpt=excerpt,
        retrieved_at=retrieved_at or utc_now(),
        verification_status=verification_status,
        extraction_method=extraction_method,
        confidence_level=confidence_level,
        confidence_score=confidence_score,
        fingerprint=fingerprint,
    )
    session.add(evidence)
    _flush_or_duplicate(session, "Evidence with the same field, source and excerpt already exists")
    session.expire(company, ["research_evidence"])
    _record_site_headcount(company, evidence)
    refresh_company_status(session, company)
    return evidence


def confirm_evidence(session: Session, evidence: ResearchEvidence) -> None:
    """A person has reviewed a stored statement: from now on it counts like one that was entered as verified."""
    company = get_company(session, evidence.company_id)
    evidence.verification_status = VerificationStatus.VERIFIED
    session.flush()
    session.expire(company, ["research_evidence"])
    _record_site_headcount(company, evidence)
    refresh_company_status(session, company)


def add_signal(
    session: Session,
    company_id: int,
    *,
    signal_type: str,
    title: str,
    strength: int,
    description: str | None = None,
    evidence_id: int | None = None,
    verification_status: VerificationStatus = VerificationStatus.UNKNOWN,
    detected_at: datetime | None = None,
) -> BuyingSignal:
    company = get_company(session, company_id)
    _require_own_evidence(session, company_id, evidence_id)
    fingerprint = signal_fingerprint(company_id, signal_type, title)
    if any(s.fingerprint == fingerprint for s in company.buying_signals):
        raise DuplicateEntityError("Buying signal already exists for this company")
    signal = BuyingSignal(
        company_id=company_id,
        evidence_id=evidence_id,
        signal_type=signal_type,
        title=title,
        description=description,
        strength=strength,
        verification_status=verification_status,
        detected_at=detected_at or utc_now(),
        fingerprint=fingerprint,
    )
    session.add(signal)
    _flush_or_duplicate(session, "Buying signal already exists for this company")
    session.expire(company, ["buying_signals"])
    return signal


def get_evidence(session: Session, evidence_id: int) -> ResearchEvidence:
    evidence = session.get(ResearchEvidence, evidence_id)
    if evidence is None:
        raise NotFoundError(f"Evidence {evidence_id} not found")
    return evidence


def list_evidence(session: Session, company_id: int) -> list[ResearchEvidence]:
    get_company(session, company_id)
    return list(
        session.scalars(
            select(ResearchEvidence)
            .where(ResearchEvidence.company_id == company_id)
            .order_by(ResearchEvidence.id)
        )
    )
