"""Import public statements about companies from a data file, each with its source and quotation.

A row is stored only when the program finds the quotation on the page it fetched itself, under the same robots.txt and
text-and-data-mining rules as research. Nothing is marked as reviewed by a person. Rows that fail are reported.
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Campaign, Company, ResearchEvidence
from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.config import load_discovery_config
from app.discovery.geo import distance_from_center
from app.discovery.icp import campaign_criteria
from app.discovery.normalize import normalize_city, same_town
from app.modules.companies.service import add_evidence, add_location, company_dedupe_key, create_company, evidence_fingerprint
from app.research.markup import read_page
from app.research.pdf import is_pdf, read_pdf

PREFIX = "sourced:"
COLUMNS = ("company", "website", "street", "postcode", "town", "industry", "field", "value", "detail", "source_url", "quality", "as_of", "quotation")
COUNT_FIELDS = ("site_employees", "company_employees", "headquarters", "listed_team")
FIELDS = (*COUNT_FIELDS, "site_share", "one_site", "address", "canteen", "decision_maker", "signal", "benefit")
QUALITIES = ("official", "press", "directory")
_SHARE_WORDS = re.compile(r"(?i)h\u00e4lfte|half|drittel|third|viertel|quarter|\d\s?%|prozent|percent|mehrheit")


@dataclass(frozen=True)
class Outcome:
    line: int
    company: str
    field: str
    result: str  # imported | already there | refused
    detail: str = ""


def flat(text: str) -> str:
    """For comparing a quotation with a page: the same words, however they are spaced or their quotes are drawn."""
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = re.sub(r"[\u201c\u201d\u201e\u00ab\u00bb]", '"', re.sub(r"[\u2018\u2019\u201a]", "'", re.sub(r"[\u2010-\u2015]", "-", text)))
    return re.sub(r"\s+", "", text).casefold()


def page_text(content: bytes, url: str, limits) -> tuple[str, bool]:
    """(text of a page or PDF, whether text and data mining is reserved)."""
    if is_pdf(content):
        return "\n".join(read_pdf(content, limits).pages), False
    try:
        body = content.decode("utf-8")
    except UnicodeDecodeError:
        body = content.decode("cp1252", errors="replace")
    page = read_page(body, url)
    return "\n".join((page.title, page.description, page.text, page.structured_data or "")), page.reserved


def problem(row: dict[str, str]) -> str:
    if row["field"] not in FIELDS:
        return f"field must be one of {', '.join(FIELDS)}"
    if urlsplit(row["source_url"]).scheme not in ("http", "https"):
        return "source_url must be a web address"
    if row["quality"] not in QUALITIES:
        return f"quality must be one of {', '.join(QUALITIES)}"
    if not row["company"] or not row["quotation"] or not row["town"]:
        return "company, town and quotation are needed"
    if row["field"] in COUNT_FIELDS and not row["value"].isdigit():
        return "value must be a whole number"
    if row["field"] in COUNT_FIELDS and row["field"] != "headquarters" and row["value"] not in re.sub(r"[.\s,'\u202f\u00a0]", "", row["quotation"]):
        return "the quotation does not contain the number"
    if row["field"] == "site_share" and not (row["value"].isdigit() and 0 < int(row["value"]) <= 100 and _SHARE_WORDS.search(row["quotation"])):
        return "value must be a percentage, and the quotation must state a share"
    if row["as_of"] and not re.fullmatch(r"20\d\d(-\d\d){0,2}", row["as_of"]):
        return "as_of must be YYYY, YYYY-MM or YYYY-MM-DD"
    return ""


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if missing := set(COLUMNS) - set(reader.fieldnames or ()):
            raise ValueError(f"missing columns: {', '.join(sorted(missing))}")
        return [{k: (r.get(k) or "").strip() for k in COLUMNS} for r in reader]


def _key(name: str) -> str:
    return re.sub(r"\W", "", name).casefold()


def _host(url: str | None) -> str:
    return urlsplit(url or "").netloc.removeprefix("www.").lower()


def _same_place(a: str | None, b: str) -> bool:
    return bool(a) and (normalize_city(a) == normalize_city(b) or same_town(a, b))


class Importer:
    def __init__(self, session: Session, campaign_id: int, fetch: Callable[[str], tuple[str, str]], locate: Callable[[str, str, str], tuple[float, float] | None]) -> None:
        """`fetch` returns (text, problem) of a page. `locate` returns the position of street, postcode and town."""
        self.session, self.fetch, self.locate = session, fetch, locate
        self.campaign = session.get(Campaign, campaign_id)
        self.criteria = campaign_criteria(session, self.campaign, load_discovery_config())
        self._pages: dict[str, tuple[str, str]] = {}
        self._known: dict[str, list[Company]] = {}
        for company in session.scalars(select(Company).where(Company.campaign_id == campaign_id)):
            self._known.setdefault(_key(company.name), []).append(company)
            if host := _host(company.website):
                self._known.setdefault(host, []).append(company)

    def _find(self, row: dict[str, str]) -> Company | None:
        found = self._known.get(_key(row["company"])) or self._known.get(_host(row["website"]), [])
        here = [c for c in found if normalize_city(c.city) == normalize_city(row["town"])]
        return min(here or found, key=lambda c: (c.discovery_status == "excluded", c.id), default=None)

    def _quoted(self, row: dict[str, str]) -> str:
        url = row["source_url"]
        if url not in self._pages:
            self._pages[url] = self.fetch(url)
        text, failed = self._pages[url]
        if failed:
            return failed
        return "" if flat(row["quotation"]) in flat(text) else "the quotation is not on the page"

    def _company(self, row: dict[str, str]) -> Company:
        company = self._find(row) or self.session.scalar(
            select(Company).where(Company.campaign_id == self.campaign.id, Company.dedupe_key == company_dedupe_key(row["company"], row["town"])))
        if company is None:
            company = create_company(
                self.session, campaign_id=self.campaign.id, name=row["company"], industry=row["industry"] or "unknown", city=row["town"],
                website=row["website"] or None, street=row["street"] or None, postal_code=row["postcode"] or None, simulation_mode=False,
                source_url=row["source_url"])
            company.discovery_status, company.discovery_source = "needs_research", "sourced_import"
            self._known.setdefault(_key(company.name), []).append(company)
        if row["website"] and not company.website:
            company.website = row["website"]
        if row["industry"] and row["industry"] != "unknown" and company.industry_confidence not in ("medium", "high"):
            company.industry, company.industry_confidence = row["industry"], "medium"
            company.industry_reason = f"Activity described at {row['source_url']}"
        return company

    def _place(self, company: Company, row: dict[str, str]) -> int | None:
        """The site of the company in the town of the row. It is added with its position if the record has none."""
        here = [p for p in company.locations if _same_place(p.city, row["town"])]
        exact = [p for p in here if row["postcode"] and p.postal_code == row["postcode"]]
        place = (exact or here or [None])[0]
        if row["field"] != "address" or (place is not None and place.location_confidence in ("confirmed", "address_match")):
            return place.id if place else None
        position = self.locate(row["street"], row["postcode"], row["town"])
        if position is None:
            return place.id if place else None
        if place is None or (row["postcode"] and place.postal_code and place.postal_code != row["postcode"]):
            place = add_location(self.session, company.id, label=row["town"], street=row["street"] or None, postal_code=row["postcode"] or None,
                                 city=row["town"], country=company.country, latitude=position[0], longitude=position[1])
        place.latitude, place.longitude = position
        place.street, place.postal_code = row["street"] or place.street, row["postcode"] or place.postal_code
        place.location_confidence, place.coordinate_quality = "address_match", "address"
        place.distance_km = round(distance_from_center(*position, *self.criteria.center), 2) if self.criteria.center else None
        return place.id

    def add(self, line: int, row: dict[str, str]) -> Outcome:
        out = lambda result, detail="": Outcome(line, row["company"], row["field"], result, detail)  # noqa: E731
        if reason := problem(row) or self._quoted(row):
            return out("refused", reason)
        company = self._company(row)
        place = self._place(company, row)
        address = row["field"] == "address"
        field = "address" if address else PREFIX + row["field"]
        payload = row["quotation"] if address else json.dumps(
            {"value": row["value"], "detail": row["detail"], "quality": row["quality"], "as_of": row["as_of"] or None, "town": row["town"]}, ensure_ascii=False)
        stored = self.session.scalar(select(ResearchEvidence.id).where(
            ResearchEvidence.company_id == company.id, ResearchEvidence.fingerprint == evidence_fingerprint(company.id, field, row["source_url"], row["quotation"])))
        if stored is not None:
            self.session.commit()
            return out("already there", str(company.id))
        add_evidence(
            self.session, company.id, field_name=field, source_url=row["source_url"], excerpt=row["quotation"],
            value_text=f"{row['street']}, {row['postcode']} {row['town']}" if address else payload, location_id=place,
            verification_status=VerificationStatus.VERIFIED if address and row["quality"] == "official" else VerificationStatus.UNKNOWN,
            extraction_method=ExtractionMethod.WEBSITE_IMPRINT if row["quality"] == "official" else ExtractionMethod.DIRECTORY_PUBLIC)
        self.session.commit()
        return out("imported", str(company.id))
