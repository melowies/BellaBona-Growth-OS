"""Typed access to config/research.yaml."""

from __future__ import annotations

import logging
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.errors import ConfigurationError
from app.research.dates import Validity
from app.settings import Settings, get_settings

RESEARCH_FILE = "research.yaml"
# Whatever the file says, one job never holds more companies than this.
MAX_COMPANIES_CEILING = 500
TERMS_VALID_DAYS = 365
# The only source the company publishes itself. Everything else reports about it, whatever it quotes.
OFFICIAL_SOURCES = frozenset({"website"})
log = logging.getLogger(__name__)


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Budget(_M):
    pages: int = Field(default=12, ge=1, le=100)
    pdfs: int = Field(default=3, ge=0, le=20)
    sitemap_files: int = Field(default=5, ge=0, le=20)
    sitemap_urls: int = Field(default=5000, ge=0, le=50_000)
    per_kind: dict[str, int] = Field(default_factory=dict)
    # Outside the company's own website, per company. The first two cover all sources together.
    search_queries: int = Field(default=8, ge=0, le=30)
    third_party_pages: int = Field(default=12, ge=0, le=50)
    queries_per_search: int = Field(default=2, ge=0, le=5)
    pages_per_search: int = Field(default=3, ge=0, le=10)
    portal_pages: int = Field(default=4, ge=0, le=20)
    domain_candidates: int = Field(default=4, ge=0, le=6)


class Limits(_M):
    html_bytes: int = Field(default=6_000_000, gt=0)
    pdf_bytes: int = Field(default=15_000_000, gt=0)
    pdf_pages: int = Field(default=80, gt=0)
    pdf_chars: int = Field(default=400_000, gt=0)
    pdf_seconds: float = Field(default=20, gt=0)
    timeout_seconds: float = Field(default=10, gt=0)
    request_seconds: float = Field(default=60, gt=0)


class SourceSettings(_M):
    """A source with its permission. One that is off exists only here, so that the reason can be shown."""

    label: str
    enabled: bool = False
    official: bool = False
    quality: Literal["official", "register", "directory", "press"] = "directory"
    # research: read with the website. search: read afterwards, by the search stage. discovery: already in the live
    # records, research asks nothing.
    read_by: Literal["research", "search", "discovery"] = "research"
    licence: str = ""
    terms_url: str = ""
    terms_checked_on: date | None = None
    disabled_reason: str | None = None
    # Only for sources that are searched: how the answers look, the site itself, and where to ask.
    adapter: Literal["wikipedia", "wordpress"] | None = None
    address: str = ""
    search_url: str = ""
    kind: str = "press"  # of the documents found
    min_interval_seconds: float = Field(default=1.0, ge=0)

    @model_validator(mode="after")
    def _a_search_is_complete(self) -> SourceSettings:
        if self.adapter and not (self.read_by == "search" and self.address and self.search_url):
            raise ValueError(f"'{self.label}' is searched, so it needs read_by: search, address and search_url")
        return self

    @model_validator(mode="after")
    def _permission_is_documented(self) -> SourceSettings:
        if self.enabled and not (self.licence and self.terms_url and self.terms_checked_on):
            raise ValueError(f"'{self.label}' is on without licence, terms link and check date")
        if self.enabled == bool(self.disabled_reason):
            raise ValueError(f"'{self.label}' needs a reason if it is off, and none if it is on")
        if self.official != (self.quality == "official"):
            raise ValueError(f"'{self.label}': 'official' and the quality level contradict each other")
        return self

    def terms_outdated(self, today: date) -> bool:
        return self.enabled and self.terms_checked_on is not None and (today - self.terms_checked_on).days > TERMS_VALID_DAYS


class Intelligence(_M):
    """How facts are read from the documents (Phase 4C)."""

    benefit_categories: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    signal_months: tuple[float, float] = (12, 24)  # current, ageing
    vacancy_days: tuple[float, float] = (60, 120)
    fact_months: dict[str, tuple[float, float]] = Field(default_factory=dict)  # per field, the others use `default_months`
    default_months: tuple[float, float] = (12, 24)
    undated_live_days: int = Field(default=90, ge=1)  # so long an undated standing page counts as still saying it
    event_days: int = Field(default=90, ge=1)  # reports of one event lie within this time of its first date
    # Per type of signal: why it matters for a lunch offer. "workplace_change.meals" goes before "workplace_change".
    signal_relevance: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _periods_grow(self) -> Intelligence:
        if any(not 0 < a <= b for a, b in (self.signal_months, self.vacancy_days, self.default_months, *self.fact_months.values())):
            raise ValueError("a period must be positive, and 'ageing' must not end before 'current'")
        return self

    @property
    def signal_validity(self) -> Validity:
        return Validity(*self.signal_months)

    @property
    def vacancy_validity(self) -> Validity:
        return Validity(*(days / 30.44 for days in self.vacancy_days))

    def validity(self, field: str) -> Validity:
        return Validity(*self.fact_months.get(field, self.default_months))

    def relevance(self, kind: str, topic: object = None) -> str:
        return self.signal_relevance.get(f"{kind}.{topic}") or self.signal_relevance.get(kind, "")


class ResearchConfig(_M):
    max_companies_per_job: int = Field(default=10, ge=1, le=MAX_COMPANIES_CEILING)
    # The names under which this application is opened. Requests for research under any other name are refused.
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "[::1]")
    budget: Budget = Budget()
    limits: Limits = Limits()
    intelligence: Intelligence = Intelligence()
    reuse_days: int = Field(default=30, ge=0)
    text_retention_days: int = Field(default=180, ge=1)
    shared_hosts: tuple[str, ...] = ()
    sources: dict[str, SourceSettings] = Field(default_factory=dict)
    page_kinds: dict[str, tuple[str, ...]]
    job_portals: tuple[str, ...] = ()
    job_parents: tuple[str, ...] = ()
    press_topics: tuple[str, ...] = ()
    skip_words: tuple[str, ...] = ()
    languages: tuple[str, ...] = ("de", "en")

    @model_validator(mode="after")
    def _only_the_company_speaks_for_itself(self) -> ResearchConfig:
        for key, source in self.sources.items():
            if source.official and key not in OFFICIAL_SOURCES:
                raise ValueError(f"'{key}' is a third party and cannot be official")
        return self

    def outdated_terms(self, today: date) -> list[str]:
        """Sources that are on although their terms were last read more than a year ago."""
        return [key for key, source in self.sources.items() if source.terms_outdated(today)]


@lru_cache(maxsize=8)
def _load(path: str) -> ResearchConfig:
    file = Path(path)
    if not file.is_file():
        raise ConfigurationError(f"Configuration file not found: {file}")
    try:
        config = ResearchConfig.model_validate(yaml.load(file.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)))
    except Exception as exc:  # pydantic ValidationError or broken YAML
        raise ConfigurationError(f"Invalid configuration in {file.name}: {exc}") from exc
    for key in config.outdated_terms(date.today()):
        log.warning("Research source '%s': its terms were last read more than %d days ago", key, TERMS_VALID_DAYS)
    return config


def load_research_config(settings: Settings | None = None) -> ResearchConfig:
    return _load(str((settings or get_settings()).resolved_config_dir / RESEARCH_FILE))
