"""Per-record classification verdicts, resolved order-independently.

Each source record stores what it says about its company (industry, or "excluded:<category>"). Industry and
classification exclusion are derived from ALL stored verdicts, so a partial, cancelled or retried run that only
sees some records can never overwrite knowledge contributed by the others.

A company's own website may add one more verdict when it describes a customer-facing venue. It only decides when no
source record names an industry and nothing marks the company as a corporate entity. A legal form alone does not
protect a website that takes table reservations for one house: many restaurants are run by a GmbH.
"""

from __future__ import annotations

import html
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import food
from app.discovery.classify import LEGAL_FORM_NOTE, venue_from_website
from app.discovery.config import DiscoveryConfig
from app.discovery.employees import is_employee_field
from app.discovery.normalize import legal_form

PREFIX = "verdict:"
EXCLUDED = "excluded:"
WEBSITE = f"{PREFIX}website"
_RANK = {ConfidenceLevel.LOW: 0, ConfidenceLevel.MEDIUM: 1, ConfidenceLevel.HIGH: 2}
_NAMES = ["low", "medium", "high"]
_PRIORITY = {"wikidata": 2, "overpass": 1}


def upsert(session: Session, company_id: int, *, source: str, url: str, value: str, confidence: str,
           reason: str, now: datetime) -> None:
    """One row per (company, source record): updated in place when the rules or the record change."""
    from app.discovery.pipeline import evidence_fingerprint

    field = f"{PREFIX}{source}"
    row = session.scalar(select(ResearchEvidence).where(
        ResearchEvidence.company_id == company_id, ResearchEvidence.field_name == field,
        ResearchEvidence.source_url == url,
    ))
    text = (reason or value)[:480]
    level = ConfidenceLevel(confidence)
    fingerprint = evidence_fingerprint(company_id, field, url, "")
    if row is None:
        session.add(ResearchEvidence(
            company_id=company_id, field_name=field, source_url=url, excerpt=text, value_text=value,
            verification_status=VerificationStatus.INFERRED, extraction_method=ExtractionMethod.DIRECTORY_PUBLIC,
            confidence_level=level, retrieved_at=now, fingerprint=fingerprint,
        ))
        session.flush()
    else:
        row.value_text, row.excerpt, row.confidence_level, row.retrieved_at = value, text, level, now


def upsert_website_venue(session: Session, company: Company, meta_text: str, url: str, cfg: DiscoveryConfig, now: datetime) -> bool:
    """Record that the website describes a venue. A corporate entity's website never does. Returns True when it changed."""
    session.flush()
    rows = list(session.scalars(select(ResearchEvidence).where(ResearchEvidence.company_id == company.id)))
    organisation = any(is_employee_field(r.field_name) for r in rows) or any(
        r.field_name == "coordinates" and "headquarters city" in (r.excerpt or "") for r in rows)
    has_form = any(legal_form(n, set(cfg.corporate_forms)) for n in (company.name, company.legal_name)) or any(
        LEGAL_FORM_NOTE in (r.excerpt or "") for r in rows if r.field_name.startswith(PREFIX))
    venue = None if organisation or has_form else venue_from_website(meta_text, cfg)
    one_house = None if organisation or venue else food.single_venue(html.unescape(meta_text), cfg)
    category = cfg.category("restaurant_cafe_bar")
    if one_house and category:
        venue = category.key, f"{category.reason} (official website of one house: '{one_house[0]}', '{one_house[1].strip('*')}')"
    old = next((r for r in rows if r.field_name == WEBSITE), None)
    value, reason = (EXCLUDED + venue[0], venue[1]) if venue else ("unknown", "The website does not describe a customer-facing venue")
    if (old is None and venue is None) or (old is not None and (old.value_text, old.excerpt) == (value, reason)):
        return False
    upsert(session, company.id, source="website", url=old.source_url if old else url, value=value, confidence="low", reason=reason, now=now)
    return True


def exclusion_of(session: Session, company_id: int) -> tuple[bool, tuple[str, str] | None]:
    """(has verdicts, (reason, category) when every verdict excludes the company)."""
    rows = list(session.scalars(select(ResearchEvidence).where(
        ResearchEvidence.company_id == company_id, ResearchEvidence.field_name.like(PREFIX + "%"),
    ).order_by(ResearchEvidence.source_url)))
    if not rows:
        return False, None
    website = next((r for r in rows if r.field_name == WEBSITE and (r.value_text or "").startswith(EXCLUDED)), None)
    rows = [r for r in rows if r.field_name != WEBSITE]
    active = [r for r in rows if not (r.value_text or "").startswith(EXCLUDED)]
    if website is not None and all(r.value_text == "unknown" for r in active):
        return True, (website.excerpt, website.value_text[len(EXCLUDED):])
    if active or not rows:
        return True, None
    first = max(rows, key=lambda r: _PRIORITY.get(r.field_name[len(PREFIX):], 0))
    return True, (first.excerpt, first.value_text[len(EXCLUDED):])


def in_food_industry(session: Session, company_id: int) -> bool:
    """True when a source record places the company in the food industry."""
    return any(food.says_food(text) for text in session.scalars(select(ResearchEvidence.excerpt).where(
        ResearchEvidence.company_id == company_id, ResearchEvidence.field_name.like(PREFIX + "%"),
        ~ResearchEvidence.value_text.like(EXCLUDED + "%"))))


def apply_industry(session: Session, company: Company, cfg: DiscoveryConfig) -> None:
    """Set industry, confidence and reason from all verdicts plus website metadata. Manual values are kept."""
    if company.industry_manual:
        return
    session.flush()
    rows = list(session.scalars(select(ResearchEvidence).where(
        ResearchEvidence.company_id == company.id,
        ResearchEvidence.field_name.like(PREFIX + "%") | (ResearchEvidence.field_name == "industry"),
    )))
    verdicts = [r for r in rows if r.field_name != "industry" and r.value_text != "unknown"
                and not (r.value_text or "").startswith(EXCLUDED)]
    web = sorted((r for r in rows if r.field_name == "industry" and r.value_text), key=lambda r: r.value_text)
    group = lambda key: cfg.group_of_industry(key) or key
    if verdicts:
        top = sorted(verdicts, key=lambda r: (-_RANK[r.confidence_level], -_PRIORITY.get(r.field_name[len(PREFIX):], 0),
                                              r.value_text, r.source_url))[0]
        industry, rank, reason = top.value_text, _RANK[top.confidence_level], top.excerpt
        against = sorted({r.value_text for r in verdicts if group(r.value_text) != group(industry)})
        if against:
            rank = 0
            reason = f"Conflicting evidence: {industry} ({top.excerpt}); other records say {', '.join(against)}"
        made = food.PRODUCTION in reason
        trader = next((n for n in (company.name, company.legal_name) if food.is_trade(n, cfg)), None) if made else None
        tech = next((w for w in web if food.TECHNOLOGY in w.excerpt), None)
        if tech and food.says_food(reason) and not against:
            # The source says food industry, the company's own website says how: food technology.
            industry, reason = "technology", f"{tech.excerpt[:150]}; food company: {reason}"
        elif trader and not any("OpenStreetMap" in r.excerpt for r in verdicts if r.value_text == industry):
            rank, reason = 0, f"{reason}; but its name says trade ('{trader}')"
        elif web := [w for w in web if w.value_text != food.SECTOR or group(industry) != group(food.SECTOR)
                     or (made and not food.is_trade(w.excerpt, cfg))]:
            if any(group(w.value_text) == group(industry) for w in web):
                if rank == 1:
                    rank, reason = 2, f"{reason}; confirmed by website metadata"
            elif rank < 2:
                rank = 0
                reason = f"Conflicting evidence: {reason}; website metadata says {web[0].value_text}"
    elif web:
        industry, rank, reason = web[0].value_text, 0, f"Website metadata only: {web[0].excerpt}"
    else:
        if any(r.field_name.startswith(PREFIX) for r in rows):
            industry, rank, reason = "unknown", 0, "Not classified: no source record gives industry evidence"
        else:
            return
    if industry != "unknown" and (company.industry_original in (None, "unknown")):
        company.industry_original = industry
    company.industry, company.industry_confidence, company.industry_reason = industry, _NAMES[rank], reason[:300]
