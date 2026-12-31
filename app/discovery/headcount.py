"""Verified or estimated? The quality of every site headcount, derived only from what is stored.

  verified     a person or source confirmed the number for this site
  estimated    supported: it has evidence (source link and excerpt), a documented method and a confidence level
  incomplete   an estimate, or a bare number, that lacks one of the three. Shown, but it decides nothing.
  unchecked    a statement whose status is unknown or only inferred. Shown, but it decides nothing.

Missing support is never filled in by a guess, and an estimate is never relabelled as verified.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.employees import is_employee_field, scope_of_field

VERIFIED, ESTIMATED, INCOMPLETE, UNCHECKED = "verified", "estimated", "incomplete", "unchecked"
USABLE = frozenset({VERIFIED, ESTIMATED})
_RANK = {VERIFIED: 0, ESTIMATED: 1, INCOMPLETE: 2, UNCHECKED: 3}
_QUALITY_TEXT = {
    VERIFIED: "verified", ESTIMATED: "estimated", INCOMPLETE: "estimate without full support", UNCHECKED: "not checked"}

# The documented estimation methods: key -> (short name, what was done and what it cannot tell).
ESTIMATION_METHODS: dict[str, tuple[str, str]] = {
    "published_statement": (
        "published statement",
        "The number is read automatically from a sentence about this site on the company's own website. It is often "
        "rounded or out of date, and nobody has confirmed it."),
    "published_listing": (
        "published listing",
        "The number is copied from the entry for this site in a public register or directory. The entry does not say "
        "how the employees were counted."),
    # The next two are only stored after a person accepted them. Their number is the lower end of the range.
    "rounded_statement": (
        "rounded statement",
        "The source gives a rounded number for this site. A person accepted it, and the lowest number it can stand for is used."),
    "single_site": (
        "only site of the company",
        "The company states how many people it employs and that it has exactly one site. A person accepted this estimate, "
        "and its lower end is used. Nobody has confirmed the number."),
}
_METHOD_MARK = re.compile(r"\[Method: ([a-z_]+)\]")
_RANGE_MARK = re.compile(r"\[Range: (\d+)-(\d+)\]")
_LISTING = frozenset({ExtractionMethod.REGISTER_PUBLIC, ExtractionMethod.DIRECTORY_PUBLIC})


def with_method(excerpt: str, method: str) -> str:
    """The excerpt with the estimation method a person named for it."""
    if method not in ESTIMATION_METHODS:
        raise ValueError(f"Unknown estimation method '{method}'. Documented methods: {', '.join(ESTIMATION_METHODS)}")
    return f"{excerpt} [Method: {method}]"


def with_range(excerpt: str, low: int, high: int) -> str:
    return f"{excerpt} [Range: {low}-{high}]"


def estimated_range(excerpt: str | None) -> tuple[int, int] | None:
    found = _RANGE_MARK.search(excerpt or "")
    return (int(found.group(1)), int(found.group(2))) if found else None


def estimation_method(excerpt: str | None, extraction: ExtractionMethod | str | None) -> str | None:
    """The documented method behind a stored estimate, or None when the stored row does not show one."""
    named = _METHOD_MARK.search(excerpt or "")
    if named:
        return named.group(1) if named.group(1) in ESTIMATION_METHODS else None
    if extraction == ExtractionMethod.WEBSITE_IMPRINT and (excerpt or "").startswith("Website text:"):
        return "published_statement"
    return "published_listing" if extraction in _LISTING else None


@dataclass(frozen=True)
class SiteCount:
    count: int
    quality: str
    location_id: int | None = None  # None: published, but not tied to a known site
    method: str | None = None
    confidence: str | None = None
    source_url: str | None = None
    excerpt: str | None = None
    missing: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.quality in USABLE

    @property
    def quality_label(self) -> str:
        """ "verified", or "estimated: published statement, low confidence", or what an incomplete estimate lacks."""
        text = _QUALITY_TEXT[self.quality]
        if self.quality == ESTIMATED:
            bounds = estimated_range(self.excerpt)
            text += f" {bounds[0]:,} to {bounds[1]:,}" if bounds and bounds[0] != bounds[1] else ""
            return f"{text}: {self.method_label}, {self.confidence} confidence"
        return f"{text}: no {', no '.join(self.missing)}" if self.missing else text

    @property
    def method_label(self) -> str | None:
        return ESTIMATION_METHODS[self.method][0] if self.method else None

    def as_dict(self) -> dict:
        return {
            "count": self.count, "quality": self.quality, "quality_label": self.quality_label, "location_id": self.location_id,
            "method": self.method, "method_label": self.method_label,
            "method_description": ESTIMATION_METHODS[self.method][1] if self.method else None,
            "confidence": self.confidence, "source_url": self.source_url, "excerpt": self.excerpt, "missing": list(self.missing),
        }


def is_site_count(row: ResearchEvidence) -> bool:
    return (is_employee_field(row.field_name) and scope_of_field(row.field_name) == "location"
            and (row.value_text or "").isdigit())


def judge(row: ResearchEvidence, location_id: int | None = None) -> SiteCount:
    """The quality of one stored site headcount."""
    estimate = row.verification_status == VerificationStatus.ESTIMATED
    method = estimation_method(row.excerpt, row.extraction_method) if estimate else None
    confidence = str(row.confidence_level) if row.confidence_level else None
    missing: tuple[str, ...] = ()
    if row.verification_status == VerificationStatus.VERIFIED:
        quality = VERIFIED
    elif estimate:
        has_evidence = (row.source_url or "").startswith(("http://", "https://")) and bool((row.excerpt or "").strip())
        missing = tuple(label for label, ok in (
            ("source link and excerpt", has_evidence), ("documented method", method), ("confidence level", confidence)) if not ok)
        quality = INCOMPLETE if missing else ESTIMATED
    else:
        quality = UNCHECKED
    return SiteCount(count=int(row.value_text), quality=quality, location_id=row.location_id or location_id, method=method,
                     confidence=confidence, source_url=row.source_url, excerpt=row.excerpt, missing=missing)


def site_counts(company: Company, evidence: Iterable[ResearchEvidence]) -> list[SiteCount]:
    """Every site headcount of a company, best supported first. One entry per site and number."""
    rows = [r for r in evidence if is_site_count(r) and r.verification_status != VerificationStatus.SIMULATED
            and r.extraction_method != ExtractionMethod.SIMULATION]
    best: dict[tuple[int | None, int], SiteCount] = {}

    def keep(found: SiteCount) -> None:
        key = (found.location_id, found.count)
        if key not in best or _RANK[found.quality] < _RANK[best[key].quality]:
            best[key] = found

    backing: set[int] = set()  # statements without a site of their own that explain a site's stored number
    for location in company.locations:
        count = location.location_employee_count
        if count is None:
            continue
        own = [r for r in rows if int(r.value_text) == count and r.location_id in (None, location.id)]
        backing.update(id(r) for r in own)
        for row in own:
            keep(judge(row, location.id))
        if not own:
            keep(SiteCount(count=count, quality=INCOMPLETE, location_id=location.id,
                           missing=("source link and excerpt", "documented method", "confidence level")))
    for row in rows:
        if id(row) not in backing:
            keep(judge(row))
    return sorted(best.values(), key=lambda c: (_RANK[c.quality], c.location_id is None, -c.count))
