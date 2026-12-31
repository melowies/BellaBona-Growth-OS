"""Apply the current relevance, industry and headcount rules to evidence that is already stored. No network access.

Used by `app.discovery.maintenance` after a rule change. Source records are rebuilt from the HTTP cache or from
their own stored excerpt and judged again. Evidence is never deleted: a withdrawn statement is relabelled
(`rejected_employees`, `rejected_industry`) and its text says why it is not used. Every step is idempotent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Company, ResearchEvidence
from app.db.models.discovery import HttpCacheEntry
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import food, verdicts
from app.discovery.classify import classify, industry_from_website, website_industries
from app.discovery.config import DiscoveryConfig
from app.discovery.employees import (
    CHECK_FIELD, SCOPE_LABELS, checked_excerpt, is_employee_field, is_only_a_doubt, rejected_excerpt, scope_of_field,
)
from app.discovery.normalize import normalize_website
from app.discovery.ownership import Judge, page_judges
from app.discovery.pipeline import add_evidence_row
from app.discovery.providers import overpass
from app.discovery.types import Classification, RawCandidate
from app.discovery.website import employee_statements, parse_page

WEBSITE_TEXT = "Website text:"
NOT_USED = "[Not used:"
_WIKIDATA_FACT = re.compile(r"; (employees|industry|website) ")
_VERDICT_LABEL = re.compile(r"Wikidata industry '(.+?)'(?= \(|:)")
_PAGE_TITLE = re.compile(r"\(page title: (.*)\)$", re.DOTALL)
_METADATA = re.compile(r"^Website metadata \((.*?)\): (.*)$", re.DOTALL)


class PageCache:
    """Pages fetched by earlier runs, looked up by address."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.keys: dict[str, str] = {
            self._norm(url): key
            for key, url in session.execute(select(HttpCacheEntry.key, HttpCacheEntry.url).order_by(HttpCacheEntry.fetched_at))
        }

    @staticmethod
    def _norm(url: str) -> str:
        return url.strip().rstrip("/")

    def body(self, *urls: str | None) -> str | None:
        for url in urls:
            key = self.keys.get(self._norm(url)) if url else None
            if key:
                return self.session.scalar(select(HttpCacheEntry.body).where(HttpCacheEntry.key == key))
        return None

    def bodies_like(self, pattern: str) -> Iterable[str]:
        return self.session.scalars(
            select(HttpCacheEntry.body).where(HttpCacheEntry.url.like(pattern)).order_by(HttpCacheEntry.fetched_at))


# ------------------------------------------------------------------ source records
def wikidata_candidate(url: str, name: str, excerpt: str, coordinates: str | None, verdict: str | None = None) -> RawCandidate:
    """Rebuild a Wikidata record from its stored evidence.

    The excerpt lists at most three industry labels; the label an earlier verdict rests on is taken from that verdict."""
    facts = _WIKIDATA_FACT.split(excerpt)
    found = dict(zip(facts[1::2], facts[2::2], strict=False))
    count = re.match(r"\d+", found.get("employees", ""))
    labels = {c.strip() for c in found.get("industry", "").split(",")} | set(_VERDICT_LABEL.findall(verdict or ""))
    return RawCandidate(
        source="wikidata", source_id=url.rsplit("/", 1)[-1], source_url=url, name=name,
        website=normalize_website(found.get("website")),
        employees=int(count.group()) if count else None,
        categories=sorted(labels - {""}),
        coord_precision="place" if "headquarters city" in (coordinates or "") else "item", excerpt=excerpt,
    )


def stored_candidates(session: Session, pages: PageCache) -> dict[tuple[int, str], RawCandidate]:
    """(company id, source address) -> the source record behind it, for every record that can be rebuilt."""
    osm: dict[str, RawCandidate] = {}
    for body in pages.bodies_like("%overpass%"):
        try:
            elements = json.loads(body).get("elements") or []
        except (json.JSONDecodeError, AttributeError):
            continue
        osm.update((c.source_url, c) for c in overpass.parse_elements(elements))
    out: dict[tuple[int, str], RawCandidate] = {}
    coordinates = {
        (cid, url): text for cid, url, text in session.execute(
            select(ResearchEvidence.company_id, ResearchEvidence.source_url, ResearchEvidence.excerpt)
            .where(ResearchEvidence.field_name == "coordinates", ResearchEvidence.excerpt.like("wikidata %")))
    }
    judged = {
        (cid, url): text for cid, url, text in session.execute(
            select(ResearchEvidence.company_id, ResearchEvidence.source_url, ResearchEvidence.excerpt)
            .where(ResearchEvidence.field_name == f"{verdicts.PREFIX}wikidata"))
    }
    rows = session.execute(
        select(ResearchEvidence.company_id, ResearchEvidence.field_name, ResearchEvidence.source_url,
               ResearchEvidence.value_text, ResearchEvidence.excerpt)
        .where(ResearchEvidence.field_name.like("discovery:%")).order_by(ResearchEvidence.retrieved_at, ResearchEvidence.id))
    for cid, field, url, name, excerpt in rows:
        if field == "discovery:wikidata":
            out[cid, url] = wikidata_candidate(url, name or "", excerpt, coordinates.get((cid, url)), judged.get((cid, url)))
        elif url in osm:
            out[cid, url] = osm[url]
    return out


def _verdict_of(cls: Classification) -> tuple[str, str, ConfidenceLevel]:
    if cls.excluded:
        value, reason = verdicts.EXCLUDED + (cls.exclusion_category or "excluded"), cls.exclusion_reason or "Excluded"
    else:
        value, reason = cls.industry, cls.reason
    return value, (reason or value)[:480], ConfidenceLevel("low" if cls.conflict else cls.confidence)


def reclassify_records(session: Session, cfg: DiscoveryConfig, pages: PageCache) -> int:
    """Judge every stored source record again. The verdict row is updated in place; its retrieval date stays."""
    candidates = stored_candidates(session, pages)
    changed = 0
    rows = session.scalars(select(ResearchEvidence).where(
        ResearchEvidence.field_name.like(verdicts.PREFIX + "%"), ResearchEvidence.field_name != verdicts.WEBSITE))
    for row in rows:
        candidate = candidates.get((row.company_id, row.source_url))
        if candidate is None:
            continue
        new = _verdict_of(classify(candidate, cfg))
        if (row.value_text, row.excerpt, row.confidence_level) != new:
            row.value_text, row.excerpt, row.confidence_level = new
            changed += 1
    session.flush()
    return changed


# ------------------------------------------------------------------ website metadata
def _site_metadata(company: Company, rows: list[ResearchEvidence], pages: PageCache) -> tuple[str, str, bool]:
    """(title and description, address, complete) of the homepage; incomplete when only stored excerpts are left."""
    check = next((r for r in rows if r.field_name == "website_check" and r.value_text == "reachable"), None)
    url = check.source_url if check else (company.website or "")
    body = pages.body(url, company.website)
    if body is not None:
        page = parse_page(body)
        parts = (" ".join(page.title.split())[:200], " ".join(page.description.split())[:400])
        return " ".join(p for p in parts if p), url, True
    for row in rows:
        match = _METADATA.match(row.excerpt or "") if row.field_name == "industry" else None
        if match:
            return match.group(2), url, False
    title = _PAGE_TITLE.search(check.excerpt or "") if check else None
    return (title.group(1) if title else ""), url, False


def _withdrawal_reason(row: ResearchEvidence, kind: str) -> str:
    if row.value_text == food.SECTOR and kind:
        return f"the same text shows {kind}, which is recorded instead"
    if row.value_text == food.SECTOR:
        return "the food industry is named as a customer, not as the company's own business"
    return "marketing or customer wording, not evidence of the company's own industry"


def review_website_metadata(session: Session, cfg: DiscoveryConfig, pages: PageCache) -> dict[str, int]:
    """Re-read what company websites say about themselves: withdraw industries they do not support, find venues.

    A better supported industry replaces a withdrawn one. Apart from that only food technology is added, for a company
    that a source record already places in the food industry."""
    stats = {"industry_withdrawn": 0, "industry_added": 0, "venue_verdicts": 0}
    by_company: dict[int, list[ResearchEvidence]] = {}
    for row in session.scalars(select(ResearchEvidence).where(ResearchEvidence.field_name.in_(("website_check", "industry")))
                               .order_by(ResearchEvidence.id)):
        by_company.setdefault(row.company_id, []).append(row)
    companies = session.scalars(select(Company).where(Company.discovery_status.is_not(None)))
    for company in [c for c in companies if c.id in by_company]:
        rows = by_company[company.id]
        text, url, complete = _site_metadata(company, rows, pages)
        if not text:
            continue
        in_food = verdicts.in_food_industry(session, company.id)
        guess, detail = industry_from_website(text, cfg, food_company=in_food)
        supported, kind = website_industries(text, cfg, food_company=in_food)
        withdrawn = [r for r in rows if r.field_name == "industry" and r.value_text not in supported]
        for row in withdrawn:
            row.field_name = "rejected_industry"
            row.excerpt = rejected_excerpt(row.excerpt, _withdrawal_reason(row, kind))
        stats["industry_withdrawn"] += len(withdrawn)
        restated = kind in (food.PRODUCTION, food.TECHNOLOGY) and any(r.value_text == food.SECTOR for r in withdrawn)
        wanted = (complete and withdrawn) or restated or (in_food and kind == food.TECHNOLOGY)
        if guess and wanted and not company.industry_manual and not any(
            r.field_name == "industry" and r.value_text == guess for r in rows
        ):
            stats["industry_added"] += add_evidence_row(
                session, company.id, field_name="industry", source_url=url,
                excerpt=f"Website metadata ({detail}): {text[:160]}", value_text=guess,
                verification=VerificationStatus.INFERRED, extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.LOW,
            )
        stats["venue_verdicts"] += verdicts.upsert_website_venue(session, company, text, url, cfg, rows[0].retrieved_at)
    session.flush()
    return stats


# ------------------------------------------------------------------ website headcounts
def _statement(excerpt: str) -> str:
    return excerpt[len(WEBSITE_TEXT):].strip().strip('"')


def _own_names(company: Company) -> tuple[str | None, ...]:
    return company.name, company.legal_name, company.domain


def _stored_page(company: Company, row: ResearchEvidence, site: dict[str, ResearchEvidence], pages: PageCache) -> tuple[str, Judge | None]:
    """(text of the page a headcount was read from, its judge), or ("", None) when the page is no longer cached.

    The home page is cached under the address that was asked for, the evidence names the one that answered."""
    home = site.get("website_check")
    addresses = [(row.source_url, "about")]
    if home is not None:
        addresses = [(home.source_url, "home")] if home.source_url == row.source_url else [(home.source_url, "home"), *addresses]
    imprint = site.get("legal_name") or site.get("address")
    if imprint is not None and imprint.source_url not in dict(addresses):
        addresses.append((imprint.source_url, "imprint"))
    found = []
    for url, kind in addresses:
        body = pages.body(url, company.website if kind == "home" else None)
        if body:
            found.append((url, parse_page(body).text, kind))
    text = next((t for url, t, _ in found if url == row.source_url), "")
    if not text:
        return "", None
    legal = site["legal_name"].value_text if "legal_name" in site else None
    towns = [loc.city for loc in company.locations if loc.city]
    return text, page_judges(company.name, company.website or row.source_url, legal, towns, found, row.retrieved_at)[row.source_url]


def _same_passage(stored: str, read: str) -> bool:
    """Earlier versions cut the stored excerpt a few characters sooner or later."""
    short, long = sorted((stored, read), key=len)
    return len(short) > 40 and short[:-10] in long or stored == read


def _withdraw_count(company: Company, count: int, rows: list[ResearchEvidence]) -> None:
    """Remove a count from the company's derived fields and fall back to what the remaining evidence states."""
    left = [r for r in rows if is_employee_field(r.field_name) and (r.value_text or "").isdigit()]
    for loc in company.locations:
        if loc.location_employee_count == count and not any(
            r.value_text == str(count) and scope_of_field(r.field_name) == "location" for r in left
        ):
            loc.location_employee_count = None
    wide = [r for r in left if scope_of_field(r.field_name) in ("global", "unspecified")]
    if company.company_wide_employee_count == count and not any(r.value_text == str(count) for r in wide):
        company.company_wide_employee_count = int(wide[0].value_text) if wide else None
    company.employee_info = _count_label((wide or left)[0]) if left else None


def _count_label(row: ResearchEvidence) -> str:
    if not row.excerpt.startswith(WEBSITE_TEXT):
        return row.excerpt[:300]
    return f"{row.value_text} employees ({SCOPE_LABELS[scope_of_field(row.field_name)].lower()}; stated on the company website)"


def _misread_count(snippet: str, count: int, own: tuple[str | None, ...]) -> int | None:
    """The full number when only its last group was stored ("1 500" kept as 500), judged from the stored excerpt."""
    stated = [n for n, _, _ in employee_statements(snippet, own)]
    if count in stated or not 0 < count < 1000:
        return None
    return next((n for n in stated if n >= 1000 and n % 1000 == count), None)


def _correct_count(company: Company, row: ResearchEvidence, wrong: int, full: int) -> None:
    """Replace a misread number in the evidence and in the fields derived from it. The quoted text is unchanged."""
    row.value_text = str(full)
    if row.field_name == "rejected_employees":
        return
    if scope_of_field(row.field_name) == "location":
        for loc in company.locations:
            if loc.location_employee_count == wrong:
                loc.location_employee_count = full
    elif company.company_wide_employee_count == wrong:
        company.company_wide_employee_count = full
    if (company.employee_info or "").startswith(f"{wrong} employees"):
        company.employee_info = _count_label(row)


def review_website_counts(session: Session, pages: PageCache) -> dict[str, int]:
    """Withdraw stored website headcounts that are not about the company, with the reason in the evidence text. Where the
    only doubt is whose number it is, mark the count for a person's check instead: it is not used meanwhile, and not withdrawn."""
    stats = {"withdrawn": 0, "marked_for_check": 0, "reasons_added": 0, "misread_corrected": 0}
    rows = list(session.scalars(
        select(ResearchEvidence).where(ResearchEvidence.field_name.like("%employees%")).order_by(ResearchEvidence.id)))
    by_company: dict[int, list[ResearchEvidence]] = {}
    for row in rows:
        by_company.setdefault(row.company_id, []).append(row)
    sites: dict[int, dict[str, ResearchEvidence]] = {}
    for row in session.scalars(select(ResearchEvidence).where(
        ResearchEvidence.field_name.in_(("website_check", "legal_name", "address")),
        ResearchEvidence.extraction_method == ExtractionMethod.WEBSITE_IMPRINT).order_by(ResearchEvidence.id)):
        sites.setdefault(row.company_id, {})[row.field_name] = row
    for row in rows:
        # A count marked for a person's check is theirs to decide: no later run withdraws it.
        if not row.excerpt.startswith(WEBSITE_TEXT) or NOT_USED in row.excerpt or row.field_name == CHECK_FIELD:
            continue
        company = session.scalar(select(Company).where(Company.id == row.company_id).options(selectinload(Company.locations)))
        own, snippet, count = _own_names(company), _statement(row.excerpt), int(row.value_text)
        full = _misread_count(snippet, count, own)
        if full is not None:
            _correct_count(company, row, count, full)
            count = full
            stats["misread_corrected"] += 1
        text, judge = _stored_page(company, row, sites.get(company.id, {}), pages)
        page = list(employee_statements(text, own, judge))
        # The page gives the wider context; the stored excerpt decides when the page is no longer cached.
        match = next((s for s in page if s[0] == count and _same_passage(snippet, s[1])), None) or next(
            (s for s in employee_statements(snippet, own) if s[0] == count), None)
        reason = match[2] if match else "the text does not state this as a headcount"
        if row.field_name == "rejected_employees":
            row.excerpt = rejected_excerpt(row.excerpt, reason or "it could not be read as a statement about this company")
            stats["reasons_added"] += 1
            continue
        if reason is None:
            continue
        if is_only_a_doubt(reason):
            row.field_name, row.excerpt = CHECK_FIELD, checked_excerpt(row.excerpt, reason)
            stats["marked_for_check"] += 1
        else:
            row.field_name, row.excerpt = "rejected_employees", rejected_excerpt(row.excerpt, reason)
            stats["withdrawn"] += 1
        _withdraw_count(company, count, by_company[row.company_id])
    session.flush()
    return stats


def refresh_industries(session: Session, cfg: DiscoveryConfig) -> None:
    """Derive every company's industry again from its stored verdicts. Manual corrections are kept."""
    for company in session.scalars(select(Company).where(Company.discovery_status.is_not(None))):
        verdicts.apply_industry(session, company, cfg)


__all__ = [
    "PageCache", "reclassify_records", "refresh_industries", "review_website_counts",
    "review_website_metadata", "stored_candidates", "wikidata_candidate",
]
