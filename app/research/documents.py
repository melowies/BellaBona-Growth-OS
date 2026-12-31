"""Source documents: official pages of one company, from the live cache (read-only), the pilot cache or the web.

The live database is opened with SQLite's `mode=ro`. Pages it does not hold are fetched through PoliteHttp, which
checks robots.txt and rate limits, and are stored in a separate database.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConfigurationError
from app.db.base import utc_now
from app.db.models.discovery import HttpCacheEntry
from app.db.session import create_db_engine, create_session_factory
from app.discovery.config import HttpConfig
from app.discovery.http import FetchError, PoliteHttp, RobotsDisallowed
from app.discovery.normalize import canonical_domain, registrable_domain
from app.discovery.website import find_link, parse_page
from app.research.text import SourceText

# Page kinds in reading order. The first three are the pages the existing website check reads.
PAGE_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("imprint", ("impressum", "imprint", "legal-notice", "legal notice", "anbieterkennzeichnung")),
    ("about", ("ueber-uns", "über-uns", "ueber uns", "über uns", "unternehmen", "about", "company")),
    ("careers", ("karriere", "career", "jobs", "stellenangebot", "arbeiten bei")),
    ("benefits", ("benefits", "arbeitgeber", "wir-bieten", "vorteile für mitarbeit")),
    ("team", ("team", "ansprechpartner", "geschäftsführung", "geschaeftsfuehrung", "management")),
    ("locations", ("standort", "location", "niederlassung")),
    ("facts", ("zahlen", "fakten", "facts", "historie", "geschichte")),
)
# Short words also occur inside other topics: "Teamcenter", "application-lifecycle-management", "credit card facts".
# They count only at the start of the link text or of a path segment.
_LEADING_ONLY = frozenset({"team", "management", "facts", "about", "company", "location"})
_LEAD_IN = r"(?:(?:unser|das|ihr|our|the|meet the|key|zahlen (?:und|&)|figures (?:and|&))[ \-])?"
_NOT_A_PAGE = re.compile(r"\.(?:pdf|jpe?g|png|gif|webp|svg|zip|docx?|xlsx?|pptx?|mp4|ics)(?:$|\?)", re.IGNORECASE)
_CANONICAL = re.compile(r"<link\b(?=[^>]*\brel=[\"']?canonical)[^>]*\bhref=[\"']([^\"'>\s]+)", re.IGNORECASE)


@dataclass(frozen=True)
class SourceDocument:
    url: str
    text: str
    retrieved_at: datetime
    kind: str = "page"
    title: str = ""
    description: str = ""
    origin: str = "supplied"  # live_cache | pilot_cache | web | supplied
    official: bool = True  # published by the company itself
    source_key: str = "website"  # as in config/research.yaml
    published_on: str | None = None  # YYYY-MM or YYYY-MM-DD, as the page states it
    structured_data: str | None = None  # JSON-LD excerpt, a list of organisations
    shared_site: bool = False  # its pages name other companies with the same main word
    agency: bool = False  # the company places staff, so its vacancies are mostly those of clients
    own_site: bool = False  # the website was shown to be the company's own, see app/research/extract.py
    page_starts: tuple[int, ...] = ()  # PDF: where each page starts in the text of `source`
    document_id: int | None = None  # in data/research.db

    @property
    def own_voice(self) -> bool:
        """Whether "we" on this page is the company. Its job portal and a proven website speak for it as well."""
        return self.official or self.source_key in ("job_portal", "proposed_website")

    def page_of(self, position: int) -> int | None:
        """The PDF page a position lies on, counted from 1. None for a web page."""
        return sum(1 for start in self.page_starts if start <= position) or None

    @cached_property
    def source(self) -> SourceText:
        return SourceText(self.text)


@dataclass
class Collection:
    documents: list[SourceDocument] = field(default_factory=list)
    problems: list[tuple[str, str]] = field(default_factory=list)  # (url, why it is missing)


@dataclass(frozen=True)
class CachedPage:
    body: str
    fetched_at: datetime
    content_type: str | None


class LiveCache:
    """The application's HTTP cache, strictly read-only. The age of a page is reported, not judged."""

    def __init__(self, database: Path) -> None:
        self._db = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)

    def get(self, url: str) -> CachedPage | None:
        row = self._db.execute(
            "SELECT body, fetched_at, content_type FROM http_cache WHERE key = ? AND status_code < 400",
            (PoliteHttp.cache_key("GET", url, None, None),),
        ).fetchone()
        if row is None:
            return None
        return CachedPage(row[0], datetime.fromisoformat(row[1]).replace(tzinfo=timezone.utc), row[2])

    def close(self) -> None:
        self._db.close()


class PilotHttp(PoliteHttp):
    """PoliteHttp that can also tell when a page in its cache was retrieved."""

    def cached_at(self, url: str) -> datetime | None:
        if self._session_factory is None:
            return None
        with self._session_factory() as session:
            entry = session.get(HttpCacheEntry, self.cache_key("GET", url, None, None))
            return entry.fetched_at if entry else None


def pilot_session_factory(pilot_db: Path, live_db: Path) -> sessionmaker[Session]:
    """The separate page cache. Refuses the live database, so a wrong path cannot write to it."""
    if pilot_db.resolve() == live_db.resolve() or (pilot_db.exists() and live_db.exists() and pilot_db.samefile(live_db)):
        raise ConfigurationError("The pilot cache must not be the live database")
    pilot_db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{pilot_db.resolve().as_posix()}")
    HttpCacheEntry.__table__.create(engine, checkfirst=True)
    return create_session_factory(engine)


def pilot_http(config: HttpConfig, pilot_db: Path, live_db: Path, *, client: httpx.Client | None = None) -> PilotHttp:
    return PilotHttp(config, session_factory=pilot_session_factory(pilot_db, live_db), client=client)


def _domain_label(url: str | None) -> str:
    return (registrable_domain(canonical_domain(url)) or "").split(".")[0]


class DocumentCollector:
    def __init__(self, live: LiveCache | None, http: PilotHttp | None, *, max_pages: int = 7) -> None:
        """`http=None` reads cached pages only."""
        self._live = live
        self._http = http
        self._max_pages = max_pages

    def collect(self, website: str) -> Collection:
        found = Collection()
        home = self._load(website, "home", website, found)
        if home is None:
            return found
        links = home[1]
        seen = {website.rstrip("/"), home[0].url.rstrip("/")}
        for kind, words in PAGE_WORDS:
            if len(found.documents) >= self._max_pages:
                break
            candidates = [(href, text) for href, text in links if href and not _NOT_A_PAGE.search(href) and self._names_the_page(href, text, words)]
            url = find_link(candidates, home[0].url, words)
            if url is None or url.rstrip("/") in seen:
                continue
            seen.add(url.rstrip("/"))
            self._load(url, kind, website, found)
        return found

    @staticmethod
    def _names_the_page(href: str, text: str, words: tuple[str, ...]) -> bool:
        path = urlsplit(href).path.lower()
        for word in words:
            if word not in _LEADING_ONLY:
                if word in f"{href} {text}".lower():
                    return True
            elif re.match(rf"\W*{_LEAD_IN}{word}(?:s|\b)", text.lower()) or re.search(rf"/{_LEAD_IN}{word}s?(?:[/.\-_]|$)", path):
                return True
        return False

    def _load(
        self, url: str, kind: str, website: str, found: Collection
    ) -> tuple[SourceDocument, list[tuple[str, str]]] | None:
        try:
            final_url, body, fetched_at, content_type, origin = self._read(url)
        except RobotsDisallowed:
            found.problems.append((url, "blocked by robots.txt"))
            return None
        except FetchError as exc:
            found.problems.append((url, str(exc)))
            return None
        if content_type and "html" not in content_type.lower():
            found.problems.append((url, f"not a web page ({content_type})"))
            return None
        # A redirect to another organisation's site (often the parent group) is no source about this company. The
        # caches do not keep the redirect target, so the page's own canonical address is checked as well.
        canonical = _CANONICAL.search(body)
        for address in (final_url, canonical.group(1) if canonical else None):
            label = _domain_label(address) if address and "//" in address else ""
            if label and label != _domain_label(website):
                found.problems.append((url, f"belongs to another website, {urlsplit(address).hostname}"))
                return None
        page = parse_page(body)
        if len(page.text) < 40:
            found.problems.append((url, "no readable text, probably rendered by JavaScript"))
        document = SourceDocument(
            url=final_url, text=page.text, retrieved_at=fetched_at, kind=kind, origin=origin,
            title=" ".join(page.title.split())[:200], description=" ".join(page.description.split())[:400],
        )
        if page.text:
            found.documents.append(document)
        return document, page.links

    def _read(self, url: str) -> tuple[str, str, datetime, str | None, str]:
        cached = self._live.get(url) if self._live else None
        if cached is not None:
            return url, cached.body, cached.fetched_at, cached.content_type, "live_cache"
        if self._http is None:
            raise FetchError("not in the cache", url=url)
        result = self._http.get_if_allowed(url, provider="research", max_retries=1)
        fetched_at = self._http.cached_at(url) if result.from_cache else None
        origin = "pilot_cache" if result.from_cache else "web"
        return result.url, result.text, fetched_at or utc_now(), result.content_type, origin


# ------------------------------------------------------------------ relevant passages
_RELEVANT = re.compile(
    r"gmbh|\bAG\b|\bKG\b|www\.|mitarbeit|beschäftigt|belegschaft|angestellte|kolleg|köpfe|employees|colleagues|\bstaff\b|team von"
    r"|kantine|betriebsrestaurant|mittagess|essens|verpfleg|canteen|cafeteria|lunch|meal"
    r"|benefit|wir bieten|zuschuss|homeoffice|home office|altersvorsorge|jobrad|gleitzeit|urlaub|arbeitszeit"
    r"|geschäftsführ|vorstand|personalleit|\bHR\b|human resources|office manag|facility|einkauf|leiter(?:in)?\b|\bCEO\b|\bCFO\b|managing director"
    r"|\(m/w|\(w/m|wir suchen|stellenangebot|join us|we are hiring"
    r"|standort|hauptsitz|niederlassung|produktion|fertigung|werk\b|\b\d{5} [A-ZÄÖÜ]"
    r"|\binc\b|\bltd\b|\bLLC\b|headquarter|\boffices?\b|\blocations?\b|\bteam of\b|individuals|workforce|founder|\bowner\b|chief \w+ officer|\bCOO\b|head of|people & culture|people and culture"
    r"|holiday|vacation|days off|flexible work|remote|hybrid|pension|parental|insurance|allowance|vouchers?|bonus|open positions?|vacanc|relocat|new (?:site|office|building|plant)|expan|invest|founded|speciali[sz]|manufactur"
    r"|übernimmt|übernahme|acqui[rs]|finanzierungsrunde|präsenz|caterer|catering|zusätzliche|ab sofort|neubau|erweiter|umzug|umgezogen|eröffn|investi|wachstum|gegründet|spezialis|hersteller|entwickel",
    re.IGNORECASE,
)
_HEADCOUNT = re.compile(r"\d[\d.,  ]*\+?\s*(?:\w+\s+){0,2}(?:mitarbeit|beschäftigt|kolleg|köpfe|menschen|employees|people|individuals|colleagues|staff|team members|specialists|experts)", re.IGNORECASE)


def select_passages(document: SourceDocument, budget: int) -> str:
    """The parts of a page worth reading, in page order, at most `budget` characters. Gaps are marked "[...]"."""
    text = document.source.text
    if len(text) <= budget:
        return text
    lines = text.split("\n")
    scores = [0.0] * len(lines)
    for i, line in enumerate(lines):
        score = min(3, len(_RELEVANT.findall(line))) + (0.5 if i < 5 else 0)
        if _HEADCOUNT.search(line + " " + (lines[i + 1] if i + 1 < len(lines) else "")):
            score += 5
        for j in range(max(0, i - 2), min(len(lines), i + 3)):  # context decides whom a statement is about
            scores[j] = max(scores[j], score - 0.4 * abs(i - j))
    keep: set[int] = set()
    used = 0
    for i in sorted(range(len(lines)), key=lambda n: (-scores[n], n)):
        cost = min(len(lines[i]), budget // 2) + 7  # the line, its break and a possible gap mark
        if scores[i] <= 0 or used + cost > budget:
            continue
        keep.add(i)
        used += cost
    out: list[str] = []
    last = -1
    for i in sorted(keep):
        if i != last + 1:
            out.append("[...]")
        out.append(lines[i][: budget // 2])
        last = i
    return "\n".join(out)


def order_documents(documents: Iterable[SourceDocument]) -> list[SourceDocument]:
    rank = {"home": 0, **{kind: n + 1 for n, (kind, _) in enumerate(PAGE_WORDS)}}
    return sorted(documents, key=lambda d: rank.get(d.kind, len(rank)))
