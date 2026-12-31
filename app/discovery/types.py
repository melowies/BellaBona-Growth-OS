"""Plain data types shared by providers, the pipeline and the runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawCandidate:
    """One company record as published by a single source, before normalisation and deduplication.

    Missing values stay None. Nothing is guessed or inferred at this stage.
    """

    source: str
    source_id: str
    source_url: str
    name: str
    legal_name: str | None = None
    website: str | None = None
    street: str | None = None
    housenumber: str | None = None
    postcode: str | None = None
    city: str | None = None
    country: str | None = None
    lat: float | None = None
    lon: float | None = None
    employees: int | None = None
    # global | germany | regional | location | unspecified (company-wide, geography not stated).
    # "company" is accepted as a legacy alias for "unspecified".
    employees_scope: str | None = None
    # feature = the coordinates belong to the company's own site; item = a Wikidata item position;
    # place = the centre of a city/place (NOT the company's building).
    coord_precision: str = "feature"
    employee_info: str | None = None
    tags: dict[str, str] = field(default_factory=dict)
    categories: list[str] = field(default_factory=list)
    place_type: str = "company"  # office | works | industrial_site | building | company
    excerpt: str = ""
    verification: str = "inferred"  # verification status of this source's statement
    extraction: str = "directory_public"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Classification:
    industry: str  # config industry key, or "unknown"
    business_category: str
    confidence: str  # high | medium | low
    excluded: bool = False
    exclusion_reason: str | None = None
    persist_when_excluded: bool = False
    signals: list[str] = field(default_factory=list)
    reason: str = ""  # why this industry (or why unknown)
    exclusion_category: str | None = None
    conflict: bool = False  # independent evidence layers disagree on the industry
    corporate_entity: bool = False  # a company rather than a customer-facing establishment
    relevance: int = 0  # 0-100 priority score, used to order work, never to hide records


@dataclass
class ProviderResult:
    provider: str
    candidates: list[RawCandidate]
    requests: int = 0
    failed_requests: int = 0
    cache_hits: int = 0
    notes: list[str] = field(default_factory=list)
    partial: bool = False  # some queries failed or were skipped; the candidates returned are still real


class ProviderUnavailable(Exception):
    """A source could not be queried (after retries). The run continues with the other sources."""
