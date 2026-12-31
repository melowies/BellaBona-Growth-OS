"""The job stage `resolve`: turns the stored findings of one company into facts. No model, no network and no page text.

`resolve_company` can be repeated on any later day: what has expired by then is taken from the stored dates.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import utc_now
from app.db.models import Campaign, Company, CompanyLocation, ResearchEvidence
from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.icp import campaign_criteria
from app.research.claims import Site
from app.research.config import Intelligence
from app.research.decisions import Statement, decisions_of, fact_key, is_derived, rejected_statements, stated_dates, statement
from app.research.attribution import same_town
from app.research.estimates import SITE_HEADCOUNT
from app.research.manual_import import IMPORTED
from app.research.people import looks_like_person
from app.research.facts import MANUAL, UNKNOWN, Evidence, Fact
from app.research.jobs import PermanentFailure, StageContext
from app.research.queue import StageOutcome
from app.research.resolve import resolve
from app.research.results import as_row
from app.research.site_estimate import Claim, estimate
from app.research.sourced_evidence import claims_of, evidence_of
from app.research.store import ResearchStore

_OWN_VOICES = frozenset({"website", "job_portal", "proposed_website"})  # one publisher: the company


@dataclass(frozen=True)
class LiveRecord:
    """What the live records contribute. Read only."""

    sites: tuple[Site, ...]
    minimum: int
    evidence: tuple[Evidence, ...] = field(default=())
    rejected: frozenset[Statement] = frozenset()  # by a person
    rejected_estimates: frozenset[str] = frozenset()
    claims: tuple[Claim, ...] = ()  # source-checked headcount statements
    claim_towns: tuple[tuple[int, str], ...] = ()  # claim id, town it speaks of


ReadLive = Callable[[int], LiveRecord | None]


def live_reader(session_factory: sessionmaker[Session]) -> ReadLive:
    def read(company_id: int) -> LiveRecord | None:
        with session_factory() as session:
            company = session.get(Company, company_id)
            if company is None:
                return None
            places = session.scalars(select(CompanyLocation).where(CompanyLocation.company_id == company_id, CompanyLocation.city.is_not(None)).order_by(CompanyLocation.id)).all()
            rows = session.scalars(select(ResearchEvidence).where(ResearchEvidence.company_id == company_id).order_by(ResearchEvidence.id)).all()
            sites = {p.id: Site(p.city, p.postal_code, p.street) for p in places}
            minimum = campaign_criteria(session, session.get(Campaign, company.campaign_id), run_id=company.last_run_id).discovery_minimum
            decisions = decisions_of(session, company)
            dates = stated_dates(decisions)
            confirmed = [_confirmed(r, sites[r.location_id], dates.get(r.id)) for r in rows if (_is_confirmed_count(r) or _is_imported_estimate(r)) and r.location_id in sites]
            claims = claims_of(rows)
            towns = {r.id: sites[r.location_id].town for r in rows if r.location_id in sites}
            return LiveRecord(tuple(dict.fromkeys(sites.values())), minimum, (*_industry(company, rows), *confirmed, *evidence_of(rows)), *rejected_statements(decisions),
                              tuple(claims), tuple((c.id, towns[c.id]) for c in claims if c.id in towns))
    return read


def _is_confirmed_count(row: ResearchEvidence) -> bool:
    """A site headcount that a person entered and marked as verified."""
    return (row.field_name == "employees:location" and row.verification_status == VerificationStatus.VERIFIED
            and row.extraction_method == ExtractionMethod.MANUAL and (row.value_text or "").isdigit())


def _is_imported_estimate(row: ResearchEvidence) -> bool:
    """An approximate site headcount from an evidence file that a person reviewed. Its wording keeps it an estimate."""
    return (row.field_name == "employees:location" and row.verification_status == VerificationStatus.ESTIMATED
            and row.extraction_method == ExtractionMethod.MANUAL and IMPORTED in (row.excerpt or "") and (row.value_text or "").isdigit())


def _confirmed(row: ResearchEvidence, site: Site, stated_on: str | None) -> Evidence:
    return Evidence(row.id, "employee_count", str(row.value_text), row.excerpt.split(" [Range:")[0], row.source_url, row.retrieved_at.date(), "live", MANUAL, "person", scope="location", site=vars(site), as_of=stated_on, live=True)


def _industry(company: Company, rows: Sequence[ResearchEvidence]) -> list[Evidence]:
    """The industry as the application already knows it, with the record it rests on. It is not extracted again."""
    if not company.industry or company.industry == "unknown":
        return []
    if company.industry_manual:
        quality, row = MANUAL, None
    else:
        fits = [r for r in rows if (r.field_name == "industry" or r.field_name.startswith("verdict:")) and r.value_text == company.industry]
        web = [r for r in fits if r.extraction_method == ExtractionMethod.WEBSITE_IMPRINT]
        quality = "official" if web else "directory"
        row = max(web or fits, key=lambda r: (r.retrieved_at, r.id), default=None)
    seen = row.retrieved_at if row else company.updated_at
    return [Evidence(
        row.id if row else 0, "industry", company.industry, (row.excerpt if row else company.industry_reason) or "", (row.source_url if row else None) or "", seen.date(), "live", quality,
        "person" if quality == MANUAL else row.source_url if row and quality == "directory" else "company", live=True,
        details={"live_confidence": company.industry_confidence, "live_reason": company.industry_reason})]


def stored_evidence(store: ResearchStore, company_id: int) -> list[Evidence]:
    """Accepted findings, and those whose only fault is their age: they are shown as history."""
    rows = store.query(
        "SELECT f.*, d.url, d.source, d.kind, d.quality, d.publisher, d.published_on, d.retrieved_at, d.content_hash, d.duplicate_of,"
        " (SELECT o.content_hash FROM documents o WHERE o.id = d.duplicate_of) AS original_hash,"
        " (SELECT c.fetched_at FROM http_cache c WHERE c.key = 'page:' || d.company_id || ':' || d.url"
        "  AND d.id = (SELECT max(n.id) FROM documents n WHERE n.company_id = d.company_id AND n.url = d.url)) AS fetched_at"
        " FROM findings f JOIN documents d ON d.id = f.document_id WHERE f.company_id = ? ORDER BY f.id", (company_id,))
    out = []
    for row in rows:
        details = json.loads(row["details"])
        if row["outcome"] != "supported" and not details.get("expired"):
            continue
        # A page that has not changed is not stored again. The time of its last request is kept apart.
        seen = max(row["retrieved_at"], row["fetched_at"] or "")
        out.append(Evidence(
            row["id"], row["field"], row["value"] or "", row["quotation"] or "", row["url"], date.fromisoformat(seen[:10]), row["kind"], row["quality"],
            "company" if row["source"] in _OWN_VOICES else row["publisher"] or row["source"], row["original_hash"] or row["content_hash"] or "", row["published_on"],
            details.get("detail"), details.get("scope"), details.get("place"), details.get("site"), details.get("as_of"), details, row["page"]))
    return out


_AD_HEADING = re.compile(r"(?i)\s*(?:schwerpunkt|qualifikation(?:en)?)\s*:")


def resolve_company(store: ResearchStore, live: LiveRecord, company_id: int, today: date, config: Intelligence) -> list[Fact]:
    # A name stored under older rules is judged by today's: "Deine Aufgaben" is a heading, not a person.
    # "[name 1 removed]" is how the public copy writes a person, and still is one.
    stored = [e for e in stored_evidence(store, company_id) if e.field != "decision_maker" or e.value.startswith("[name ") or looks_like_person(e.value)]
    # The same goes for a line of an advertisement read as a job title, and for the colon of a label read with a role.
    stored = [replace(e, detail=e.detail.rstrip(" :")) if e.field == "decision_maker" and e.detail else e
              for e in stored if e.field != "hiring" or not _AD_HEADING.match(e.value)]
    if live.rejected:
        stored = [e for e in stored if statement(e.field, e.value, e.url, e.quotation) not in live.rejected]
    facts = resolve([*stored, *live.evidence], live.sites, today, config, minimum=live.minimum)
    facts = _with_claims(facts, live, today)
    return [_without_estimate(f) if live.rejected_estimates and is_derived(row := as_row(f)) and fact_key(row) in live.rejected_estimates else f for f in facts]


def _with_claims(facts: list[Fact], live: LiveRecord, today: date) -> list[Fact]:
    """Where the pages read by research leave a site open, source-checked statements may give an estimate."""
    if not live.claims:
        return facts
    towns, out = dict(live.claim_towns), []
    for fact in facts:
        if fact.field == SITE_HEADCOUNT and fact.details["label"] not in ("verified",):
            here = [c for c in live.claims if same_town(towns.get(c.id, ""), str(fact.details["site"]["town"]))]
            base = {k: fact.details[k] for k in ("site", "known_site", "minimum")}
            found = estimate(here, base, live.minimum, today) if here else None
            if found is not None and (fact.details["label"] == UNKNOWN or found.details["label"] in ("verified", "estimated")):
                fact = found
        out.append(fact)
    return out


def _without_estimate(fact: Fact) -> Fact:
    kept = {k: fact.details[k] for k in ("site", "known_site", "minimum")}
    return replace(fact, value=None, state=UNKNOWN, confidence=None, finding_ids=(), details={**kept, "label": UNKNOWN, "low": None, "high": None, "notes": ["A person rejected the estimate for this site."]})


def save_facts(db: sqlite3.Connection, company_id: int, facts: Sequence[Fact], today: date) -> None:
    """Replaces the facts of the company. They can always be calculated again from the findings."""
    db.execute("DELETE FROM facts WHERE company_id = ?", (company_id,))
    db.executemany(
        "INSERT INTO facts (company_id, field, value, confidence, state, finding_ids, details, as_of) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(company_id, f.field, f.value, f.confidence, f.state, json.dumps(f.finding_ids), json.dumps(f.details, ensure_ascii=False), today.isoformat()) for f in facts])


class ResolveStage:
    name, uses_model = "resolve", False

    def __init__(self, store: ResearchStore, read: ReadLive, config: Intelligence, *, today: Callable[[], date] = lambda: utc_now().date()) -> None:
        self._store, self._read, self._config, self._today = store, read, config, today

    def run(self, context: StageContext) -> StageOutcome:
        live = self._read(context.company_id)
        if live is None:
            raise PermanentFailure("The company no longer exists")
        today = self._today()
        facts = resolve_company(self._store, live, context.company_id, today, self._config)
        return StageOutcome({
            "facts": dict(Counter(f.field for f in facts)), "contested": sum(f.contested for f in facts),
            "site_headcounts": dict(Counter(str(f.details["label"]) for f in facts if f.field == SITE_HEADCOUNT)),
        }, lambda db: save_facts(db, context.company_id, facts, today))
