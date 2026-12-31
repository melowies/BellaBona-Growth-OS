"""Official company website check (homepage + imprint/"Impressum"), robots.txt aware.

Only data a company publishes about itself is read: whether the site answers, the legal name and
registered address from the imprint, and employee counts stated in plain text. Nothing is guessed:
if a page does not state a value, the value stays unknown. No contact persons, e-mail addresses or
phone numbers are collected (Phase 4).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.db.base import utc_now
from app.db.models import Company, ResearchEvidence
from app.db.models.enums import ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery.config import DiscoveryConfig, ProviderSettings
from app.discovery.http import DiscoveryInterrupted, FetchError, PoliteHttp, RobotsDisallowed
from app.discovery import verdicts
from app.discovery.classify import industry_from_website
from app.discovery.employees import (
    CHECK_FIELD, SCOPE_LABELS, checked_excerpt, classify_scope, count_rejection, is_only_a_doubt, field_name as employee_field, is_somebody_elses, named_site, rejected_excerpt,
)
from app.discovery.icp import IcpCriteria, criteria_lookup
from app.discovery.normalize import name_similarity, normalize_city, normalize_postcode
from app.discovery.pipeline import (
    CONFIDENCE_RANK,
    add_evidence_row,
)
from app.discovery.status import refresh_company_status

if TYPE_CHECKING:
    from app.discovery.ownership import Judge

SOURCE_KEY = "website"
_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "address", "footer", "header", "ul", "table"}
_SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}
_IMPRINT_WORDS = ("impressum", "imprint", "legal-notice", "legal notice", "rechtliche hinweise", "anbieterkennzeichnung")
_ABOUT_WORDS = ("ueber-uns", "über-uns", "ueber uns", "über uns", "unternehmen", "about", "company", "karriere", "careers")

_LEGAL_NAME = re.compile(
    r"([A-ZÄÖÜ][\wÄÖÜäöüß&.'’\-]*(?:[ \t]+[\wÄÖÜäöüß&.,'’\-]+){0,6}?[ \t]+"
    r"(?:GmbH(?:[ \t]*&[ \t]*Co\.?[ \t]*KG)?|AG(?:[ \t]*&[ \t]*Co\.?[ \t]*KG)?|SE|KGaA|KG|UG(?:[ \t]*\(haftungsbeschränkt\))?|eG|mbH|e\.V\.))"
)
_ADDRESS = re.compile(
    r"([A-ZÄÖÜ][\wäöüß.\- ]{2,40}?[ \t]+\d{1,4}[ \t]?[a-zA-Z]?(?:[ \t]*[-–/][ \t]*\d{1,4}[a-zA-Z]?)?)"
    r"[ \t]*[,\n]?[ \t]*(?:D-)?(\d{5})[ \t]+([A-ZÄÖÜ][\wäöüß.\-/ ()]{1,40})"
)
# Spaces used as thousands separators ("1 500"): normal, non-breaking, figure, thin and narrow non-breaking.
# Digits right before the first group mean the numbers are neighbours ("0911 123 500"), not one number. A year may
# precede it ("2024 1 500").
_SPACED_NUMBER = r"(?:(?<!\d)(?<!\d[ \xa0\u2007\u2009\u202f.,/\-–])|(?<=\b(?:19|20)\d\d[ \xa0\u2007\u2009\u202f]))[1-9]\d{0,2}(?P<sep>[ \xa0\u2007\u2009\u202f])\d{3}(?:(?P=sep)\d{3})*"
_EMPLOYEES = re.compile(
    r"(?P<qual>über|mehr als|rund|ca\.|circa|knapp|etwa|more than|over|around|approximately)?\s*"
    rf"(?P<num>\d{{1,3}}(?:[.,]\d{{3}})+|{_SPACED_NUMBER}|\d{{2,6}})\s*\+?\s*"
    r"(?P<unit>Mitarbeiter(?:innen)?(?: und Mitarbeitern?)?n?|Mitarbeitenden?|Beschäftigten?|Angestellte|Kolleginnen und Kollegen|employees|colleagues)(?!\w)",
    re.IGNORECASE,
)
# A number after one of these words is a label or another fact of its own: "Halle 3 250 Mitarbeiter". Not when the
# word already has its number: "25 Jahren 1 500 Mitarbeiter".
_OWN_NUMBER_BEFORE = re.compile(
    r"(?<!\d )(?:\b(?:halle|haus|gebäude|werk|standorte?|nr\.?|nummer|no\.?|platz|top|seite|phase|stufe|kapitel|abb\.?|tor|block|jahre?n?|länder|kunden"
    r"|projekte|filialen|niederlassungen|years|countries|locations|sites|customers|projects|building|page"
    r"|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)|stra(?:ß|ss)e|str\.|weg|allee)[ \xa0:]*$",
    re.IGNORECASE,
)
_PER_CONTEXT = re.compile(r"(pro|je|jede[rn]?|für|per|bis zu|ab|mindestens)\s*$", re.IGNORECASE)


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.description = ""
        self.links: list[tuple[str, str]] = []
        self._text: list[str] = []
        self._skip = 0
        self._in_title = False
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            a = dict(attrs)
            if (a.get("name") or a.get("property") or "").lower() in {"description", "og:description"} and not self.description:
                self.description = (a.get("content") or "")[:400]
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._link_text = []
        if tag in _BLOCK_TAGS:
            self._text.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._link_text).strip()))
            self._href = None
        if tag in _BLOCK_TAGS:
            self._text.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip:
            return
        self._text.append(data)
        if self._href is not None:
            self._link_text.append(data.strip())

    @property
    def text(self) -> str:
        raw = "".join(self._text)
        lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in raw.split("\n")]
        return "\n".join(ln for ln in lines if ln)


def parse_page(html: str) -> _PageParser:
    parser = _PageParser()
    try:
        parser.feed(html[:1_500_000])
    except Exception:  # malformed markup must never fail a run
        pass
    return parser


def find_link(links: list[tuple[str, str]], base_url: str, words: tuple[str, ...]) -> str | None:
    base_host = (urlsplit(base_url).hostname or "").removeprefix("www.")
    for href, text in links:
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        hay = f"{href} {text}".lower()
        if any(w in hay for w in words):
            url = urljoin(base_url, href)
            host = (urlsplit(url).hostname or "").removeprefix("www.")
            if host == base_host and url.startswith(("http://", "https://")):
                return url.split("#")[0]
    return None


# Imprint prose that runs into the company name ("Bilder wurden durch die Firma X GmbH").
_LEGAL_LEAD_IN = re.compile(
    r"^(?:.*\b(?:von|durch)[ ](?:der|die|das)(?:[ ]Firma)?[ ]"
    r"|.*\b(?:ist|sind|wird|wurden?|werden)\b.*\b(?:der|die|das|eine?)(?:[ ]Firma)?[ ]"
    r"|(?:Internetseiten?|Webseiten?|Website|Homepage)[ ](?:der|von)[ ]"
    r"|(?:Copyright|Impressum|Imprint)\b[\s\d\-–,.©:]*)",
)
_LEGAL_FORM_ONLY = re.compile(r"^(?:gemeinnützige[ ])?(?:g?GmbH|AG|SE|KG|KGaA|UG|eG|mbH|e\.V\.)", re.IGNORECASE)


def clean_legal_name(name: str) -> str | None:
    """Drop sentence text in front of a legal name; None when no name is left."""
    cleaned = _LEGAL_LEAD_IN.sub("", re.sub(r"\s+", " ", name)).strip(" ,.;:-–")
    if not cleaned or _LEGAL_FORM_ONLY.match(cleaned):
        return None
    return cleaned


def extract_legal_name(text: str) -> str | None:
    for line in text.split("\n")[:400]:
        match = _LEGAL_NAME.search(line)
        if match and len(match.group(1)) <= 90:
            name = clean_legal_name(match.group(1))
            if name:
                return name
    return None


def extract_address(text: str) -> tuple[str, str, str] | None:
    match = _ADDRESS.search(text)
    if not match:
        return None
    street, postcode, city = (m.strip() for m in match.groups())
    city = re.split(r"\s{2,}|\s(?:Tel|Telefon|Fax|E-?Mail|Geschäftsführer|Vorstand|Handelsregister|USt)\b", city)[0].strip(" ,.;")
    return street, postcode, city


def employee_statements(
    text: str, own_names: tuple[str | None, ...] = (), judge: Judge | None = None,
) -> Iterator[tuple[int, str, str | None]]:
    """(count, surrounding text, why it is not this company's headcount or None) for every plausible statement.

    `judge` (app/discovery/ownership.py) knows the whole page and adds the checks for parent groups and past figures."""
    for match in _EMPLOYEES.finditer(text):
        prefix = text[max(0, match.start() - 12): match.start()]
        if _PER_CONTEXT.search(prefix):
            continue
        start_num, digits = match.start("num"), match.group("num")
        if match.group("sep") and not match.group("qual") and _OWN_NUMBER_BEFORE.search(text[max(0, start_num - 25): start_num]):
            digits = digits[-3:]  # two neighbouring numbers: only the last one counts employees
            start_num = match.end("num") - 3
        num = int(re.sub(r"\D", "", digits))
        if not 10 <= num <= 500_000:
            continue
        start = max(0, match.start() - 60)
        end = min(len(text), match.end() + 60)
        snippet = " ".join(text[start:end].split())
        if re.search(r"(suchen|gesucht|stellen|bewerb|werden sie|join)", snippet, re.IGNORECASE):
            continue
        reason = count_rejection(
            text[max(0, start_num - 400): start_num], digits, text[match.end(): match.end() + 160], own_names,
        )
        if reason is None and judge:
            reason = judge(start_num, match.end("num"), match.end())
        yield num, snippet, reason


def extract_employees(text: str, own_names: tuple[str | None, ...] = ()) -> tuple[int, str] | None:
    """First published employee count that is about the company itself, with its surrounding text as evidence."""
    return next(((num, snippet) for num, snippet, reason in employee_statements(text, own_names) if reason is None), None)


@dataclass
class SiteSnapshot:
    company_id: int
    name: str
    website: str
    postcodes: set[str]
    city_norm: set[str]


@dataclass
class SiteResult:
    company_id: int
    website: str
    reachable: bool = False
    final_url: str | None = None
    title: str | None = None
    description: str | None = None
    imprint_url: str | None = None
    legal_name: str | None = None
    address: tuple[str, str, str] | None = None
    employees: tuple[int, str, str] | None = None  # (count, snippet, url)
    rejected_employees: list[tuple[int, str, str, str]] = field(default_factory=list)  # (count, snippet, url, reason)
    error: str | None = None
    robots_blocked: bool = False


def check_site(snap: SiteSnapshot, http: PoliteHttp, cfg: ProviderSettings) -> SiteResult:
    result = SiteResult(company_id=snap.company_id, website=snap.website)
    interval = cfg.per_host_min_interval_seconds
    try:
        home = http.get_if_allowed(
            snap.website, provider=SOURCE_KEY, min_interval=interval, timeout=cfg.timeout_seconds, max_retries=1,
        )
    except RobotsDisallowed:
        result.robots_blocked, result.error = True, "blocked by robots.txt"
        return result
    except FetchError as exc:
        result.error = str(exc)
        return result
    result.reachable, result.final_url = True, home.url
    page = parse_page(home.text)
    result.title = " ".join(page.title.split())[:200] or None
    result.description = " ".join(page.description.split())[:400] or None
    texts = [(home.url, page.text, "home")]
    imprint = find_link(page.links, home.url, _IMPRINT_WORDS)
    about = find_link(page.links, home.url, _ABOUT_WORDS)
    for url, kind in ((imprint, "imprint"), (about, "about")):
        if not url or url == home.url:
            continue
        try:
            sub = http.get_if_allowed(url, provider=SOURCE_KEY, min_interval=interval, timeout=cfg.timeout_seconds, max_retries=1)
        except (FetchError, RobotsDisallowed):
            continue
        sub_page = parse_page(sub.text)
        texts.append((sub.url, sub_page.text, kind))
        if kind == "imprint":
            result.imprint_url = sub.url
            legal = extract_legal_name(sub_page.text)
            if legal and name_similarity(legal, snap.name) >= 0.5:
                result.legal_name = legal
            result.address = extract_address(sub_page.text)
    if result.imprint_url is None:
        legal = extract_legal_name(page.text)
        if legal and name_similarity(legal, snap.name) >= 0.5:
            result.legal_name = legal
    own_names = (snap.name, result.legal_name, urlsplit(snap.website).hostname)
    from app.discovery.ownership import page_judges  # it imports app.research, which imports this module

    judges = page_judges(snap.name, snap.website, result.legal_name, snap.city_norm, texts, utc_now())
    for url, text, _ in texts:
        foreign = False  # a page that quotes somebody else's headcount is no reliable source for this company's
        for count, snippet, reason in employee_statements(text, own_names, judges[url]):
            if reason is None:
                if foreign:
                    continue
                result.employees = (count, snippet, url)
                return result
            foreign = foreign or is_somebody_elses(reason)
            if len(result.rejected_employees) < 3:
                result.rejected_employees.append((count, snippet, url, reason))
    return result


def site_for_count(company: Company, snippet: str):
    """The verified site a location headcount belongs to. A count naming another town is never attached here."""
    place = (named_site(snippet) or "").casefold()
    for loc in company.locations:
        if loc.location_confidence not in ("confirmed", "address_match"):
            continue
        if not place or place in (loc.city or "").casefold():
            return loc
    return None


def apply_result(
    session: Session, company: Company, result: SiteResult, snap: SiteSnapshot,
    criteria: IcpCriteria | None, cfg: DiscoveryConfig,
) -> dict[str, int]:
    """Persist one site check as evidence and refresh the company's derived status."""
    now = utc_now()
    counts = {"checked": 1, "reachable": 0, "imprint": 0, "address_confirmed": 0, "employees": 0, "evidence": 0}
    if not result.reachable:
        counts["evidence"] += add_evidence_row(
            session, company.id, field_name="website_check", source_url=result.website,
            excerpt=f"Website check failed: {result.error or 'no response'}", value_text="unreachable",
            verification=VerificationStatus.UNKNOWN, extraction=ExtractionMethod.WEBSITE_IMPRINT, retrieved_at=now,
        )
        refresh_company_status(session, company, cfg, criteria)
        return counts
    counts["reachable"] = 1
    counts["evidence"] += add_evidence_row(
        session, company.id, field_name="website_check", source_url=result.final_url or result.website,
        excerpt=f"Official website answered" + (f" (page title: {result.title})" if result.title else ""),
        value_text="reachable", verification=VerificationStatus.VERIFIED,
        extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.HIGH, retrieved_at=now,
    )
    imprint_src = result.imprint_url or result.final_url or result.website
    if result.imprint_url:
        counts["imprint"] = 1
    if result.legal_name:
        counts["evidence"] += add_evidence_row(
            session, company.id, field_name="legal_name", source_url=imprint_src,
            excerpt=f"Imprint names the legal entity '{result.legal_name}'", value_text=result.legal_name,
            verification=VerificationStatus.VERIFIED, extraction=ExtractionMethod.WEBSITE_IMPRINT,
            confidence=ConfidenceLevel.HIGH, retrieved_at=now,
        )
        if company.legal_name is None:
            company.legal_name = result.legal_name[:200]
    if result.address:
        street, postcode, city = result.address
        addr = f"{street}, {postcode} {city}"
        known_postcodes = snap.postcodes
        same_site = bool(known_postcodes) and normalize_postcode(postcode) in known_postcodes
        counts["evidence"] += add_evidence_row(
            session, company.id, field_name="address", source_url=imprint_src,
            excerpt=f"Imprint publishes the registered address: {addr}", value_text=addr,
            verification=VerificationStatus.VERIFIED if (same_site or not known_postcodes) else VerificationStatus.INFERRED,
            extraction=ExtractionMethod.WEBSITE_IMPRINT, confidence=ConfidenceLevel.HIGH, retrieved_at=now,
        )
        if same_site:
            counts["address_confirmed"] = 1
            for loc in company.locations:
                if normalize_postcode(loc.postal_code) == normalize_postcode(postcode) and loc.latitude is not None:
                    if CONFIDENCE_RANK.get(loc.location_confidence or "none", 0) < CONFIDENCE_RANK["confirmed"]:
                        loc.location_confidence = "confirmed"
                        loc.location_note = "Imprint address matches this site's postcode"
        if company.postal_code is None and company.street is None:
            company.street, company.postal_code = street[:200], postcode
            if company.city in (None, "", "Unknown"):
                company.city = city[:80]
    for count, snippet, url, reason in result.rejected_employees:
        counts["evidence"] += add_evidence_row(
            session, company.id, field_name=CHECK_FIELD if is_only_a_doubt(reason) else "rejected_employees", source_url=url,
            excerpt=(checked_excerpt if is_only_a_doubt(reason) else rejected_excerpt)(f"Website text: \"{snippet}\"", reason), value_text=str(count),
            verification=VerificationStatus.UNKNOWN, extraction=ExtractionMethod.WEBSITE_IMPRINT,
            confidence=ConfidenceLevel.LOW, retrieved_at=now,
        )
    if result.employees:
        count, snippet, url = result.employees
        scope = classify_scope(snippet)
        if add_evidence_row(
            session, company.id, field_name=employee_field(scope), source_url=url,
            excerpt=f"Website text: \"{snippet}\"", value_text=str(count),
            verification=VerificationStatus.ESTIMATED, extraction=ExtractionMethod.WEBSITE_IMPRINT,
            confidence=ConfidenceLevel.LOW, retrieved_at=now,
        ):
            counts["employees"] = 1
            counts["evidence"] += 1
            if scope in ("global", "unspecified") and company.company_wide_employee_count is None:
                company.company_wide_employee_count = count
            if company.employee_info is None or scope == "location":
                company.employee_info = f"{count} employees ({SCOPE_LABELS[scope].lower()}; stated on the company website)"[:300]
            if scope == "location":
                target = site_for_count(company, snippet)
                if target is not None and target.location_employee_count is None:
                    target.location_employee_count = count
    meta_text = " ".join(x for x in (result.title, result.description) if x)
    if meta_text and not company.industry_manual:
        guess, detail = industry_from_website(meta_text, cfg, food_company=verdicts.in_food_industry(session, company.id))
        if guess:
            if add_evidence_row(
                session, company.id, field_name="industry", source_url=result.final_url or result.website,
                excerpt=f"Website metadata ({detail}): {meta_text[:160]}", value_text=guess,
                verification=VerificationStatus.INFERRED, extraction=ExtractionMethod.WEBSITE_IMPRINT,
                confidence=ConfidenceLevel.LOW, retrieved_at=now,
            ):
                counts["evidence"] += 1
            verdicts.apply_industry(session, company, cfg)
    if meta_text:
        verdicts.upsert_website_venue(session, company, meta_text, result.final_url or result.website, cfg, now)
    refresh_company_status(session, company, cfg, criteria)
    return counts


class WebsiteVerifier:
    key = SOURCE_KEY
    label = "Official company websites"

    def __init__(self, session_factory: sessionmaker[Session], http: PoliteHttp, cfg: DiscoveryConfig) -> None:
        self.session_factory = session_factory
        self.http = http
        self.cfg = cfg
        self.settings = cfg.providers[SOURCE_KEY]

    def select(self, session: Session, campaign_id: int, company_ids: list[int]) -> tuple[list[SiteSnapshot], int]:
        """Unchecked official websites, most relevant first, and how many were left for a later run."""
        checked = set(
            session.scalars(
                select(ResearchEvidence.company_id).where(
                    ResearchEvidence.company_id.in_(company_ids), ResearchEvidence.field_name == "website_check"
                )
            )
        ) if company_ids else set()
        snaps: list[tuple[int, SiteSnapshot]] = []
        priority = {i for g in self.cfg.industry_groups if g.priority for i in g.industries}
        rows = session.scalars(
            select(Company).where(Company.id.in_(company_ids), Company.website.is_not(None))
            .options(selectinload(Company.locations))
        ) if company_ids else []
        for company in rows:
            if company.id in checked or company.discovery_status == "excluded":
                continue
            rank = (3 if company.industry in priority else 0) + (2 if company.discovery_status in {"needs_review", "icp_match"} else 0) + (1 if company.company_wide_employee_count else 0)
            snaps.append((rank, SiteSnapshot(
                company_id=company.id, name=company.name, website=company.website or "",
                postcodes={p for p in (normalize_postcode(l.postal_code) for l in company.locations) if p}
                | ({normalize_postcode(company.postal_code)} - {None}),
                city_norm={normalize_city(l.city) for l in company.locations if l.city},
            )))
        snaps.sort(key=lambda t: (-t[0], t[1].company_id))
        limit = self.settings.max_sites_per_run
        return [snap for _, snap in snaps[:limit]], max(0, len(snaps) - limit)

    def run(
        self, snaps: list[SiteSnapshot], *, checkpoint: Callable[[], None],
        emit: Callable[..., None], progress: Callable[[dict], None] | None = None,
    ) -> dict[str, int]:
        totals = {"checked": 0, "reachable": 0, "imprint": 0, "address_confirmed": 0, "employees": 0, "evidence": 0,
                  "failed": 0, "robots_blocked": 0}
        if not snaps:
            return totals
        icp_criteria: IcpCriteria | None = None
        with ThreadPoolExecutor(max_workers=self.settings.workers) as pool:
            futures = {}
            it = iter(snaps)
            pending = set()

            def submit_next() -> bool:
                snap = next(it, None)
                if snap is None:
                    return False
                fut = pool.submit(check_site, snap, self.http, self.settings)
                futures[fut] = snap
                pending.add(fut)
                return True

            for _ in range(self.settings.workers * 2):
                if not submit_next():
                    break
            try:
                while pending:
                    done_now = next(as_completed(list(pending)))
                    pending.discard(done_now)
                    snap = futures.pop(done_now)
                    try:
                        checkpoint()
                    except DiscoveryInterrupted:
                        for f in pending:
                            f.cancel()
                        raise
                    try:
                        result = done_now.result()
                    except Exception as exc:  # one site must never abort the stage
                        result = SiteResult(company_id=snap.company_id, website=snap.website, error=f"{type(exc).__name__}")
                    with self.session_factory() as session:
                        company = session.get(Company, snap.company_id)
                        if company is not None:
                            icp_criteria = icp_criteria or criteria_lookup(session, self.cfg)(company)
                            counts = apply_result(session, company, result, snap, icp_criteria, self.cfg)
                            session.commit()
                            for k, v in counts.items():
                                totals[k] = totals.get(k, 0) + v
                    if not result.reachable:
                        totals["failed"] += 1
                    if result.robots_blocked:
                        totals["robots_blocked"] += 1
                    if progress:
                        progress(dict(totals))
                    submit_next()
            except DiscoveryInterrupted:
                for f in pending:
                    f.cancel()
                raise
        return totals
