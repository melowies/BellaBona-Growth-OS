"""The interface every source of documents keeps to."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

from app.research.config import Budget, SourceSettings
from app.research.dedupe import content_hash

if TYPE_CHECKING:
    from app.research.claims import CompanyContext

# States of a document. Only OK has a text.
OK = "ok"
RESERVED = "reserved"          # the owner reserved text and data mining
BLOCKED = "blocked"            # robots.txt, or an address that must not be requested
UNREACHABLE = "unreachable"    # HTTP error, timeout, no connection
OTHER_SITE = "other_site"      # the page belongs to somebody else's website
NO_TEXT = "no_text"            # almost no text, usually built with JavaScript
WRONG_TYPE = "wrong_type"
TOO_LARGE = "too_large"
NO_MATCH = "no_match"          # the source has no record that is certainly this company
ENCRYPTED, SCANNED, BROKEN = "encrypted", "scanned", "broken"  # PDF only

_DATE = re.compile(r"\d{4}-\d{2}(?:-\d{2})?", re.ASCII)


@dataclass(frozen=True)
class SourceInfo:
    key: str
    label: str
    enabled: bool
    official: bool  # published by the company itself
    quality: str    # official | register | directory | press
    licence: str
    terms_url: str
    terms_checked_on: date | None
    read_by: str = "research"
    disabled_reason: str | None = None

    @classmethod
    def from_settings(cls, key: str, settings: SourceSettings) -> SourceInfo:
        return cls(key, **settings.model_dump(include={f.name for f in fields(cls)} - {"key"}))


@dataclass(frozen=True)
class CollectedDocument:
    """One page or file as a source delivers it, or the reason why it could not be read."""

    url: str
    source: str
    kind: str
    status: str
    retrieved_at: datetime
    official: bool
    quality: str
    pages: tuple[str, ...] = ()  # one text for a web page, one per page for a PDF
    paged: bool = False
    status_reason: str | None = None
    final_url: str | None = None
    content_type: str | None = None
    title: str = ""
    description: str = ""
    published_on: str | None = None  # ISO date, or year and month when the page says no more
    published_method: str | None = None
    publisher: str | None = None
    structured_data: str | None = None
    truncated: bool = False
    temporary: bool = False  # could not be read now, but may be readable soon
    unchanged: bool = False  # already stored and still valid: only the time of retrieval may be new
    # For the next request of this page, kept apart from the document:
    etag: str | None = None
    last_modified: str | None = None
    links: tuple[tuple[str, str], ...] = ()

    @property
    def text(self) -> str:
        return "\n".join(self.pages)

    @property
    def content_hash(self) -> str | None:
        return content_hash("\f".join(self.pages), self.structured_data) if self.status == OK else None


def with_origin(document: CollectedDocument, info: SourceInfo, company_name: str) -> CollectedDocument:
    """The document with the origin its source is registered with. No adapter can make a third party official: a press
    text that quotes the company is still press."""
    published = valid_publication(document.published_on, document.retrieved_at)
    return replace(
        document, source=info.key, official=info.official, quality=info.quality,
        publisher=document.publisher or (company_name if info.official else info.label),
        published_on=published, published_method=document.published_method if published else None,
    )


def valid_publication(value: str | None, retrieved_at: datetime) -> str | None:
    """An ISO date, or year and month only ("2025-03"). Nothing is added to it. Impossible and future dates are dropped."""
    if not value or not _DATE.fullmatch(value):
        return None
    try:
        first_day = date.fromisoformat(value if len(value) == 10 else f"{value}-01")
    except ValueError:
        return None
    return value if first_day <= (retrieved_at + timedelta(days=1)).date() else None  # a day for other time zones


class Source(Protocol):
    info: SourceInfo

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterable[CollectedDocument]: ...
