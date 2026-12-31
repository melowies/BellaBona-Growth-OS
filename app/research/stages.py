"""The stages of a research job: `plan`, `fetch` and `search`. `extract`, `resolve` and `score` are in extract_stage.py, resolve_stage.py and score_stage.py. Later phases add theirs in `build_stages`."""

from __future__ import annotations

import sqlite3
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_loader import CityConfig
from app.db.models.company import Company, CompanyLocation
from app.discovery.config import HttpConfig
from app.discovery.geo import within_radius
from app.discovery.http import PoliteHttp
from app.research.claims import CompanyContext, Site
from app.research.collect import CollectionReport, collect
from app.research.config import ResearchConfig
from app.research.documents import LiveCache
from app.research.domains import Candidate
from app.research.extract_stage import ExtractStage, ProviderFactory
from app.research.jobs import PermanentFailure, Stage, StageContext, TemporaryFailure
from app.research.proposals import METHOD, match_websites, read_companies
from app.research.queue import StageOutcome
from app.research.resolve_stage import ResolveStage, live_reader
from app.research.score_stage import Scorer, ScoreStage
from app.research.sources.registry import build_search_sources, build_sources
from app.research.sources.website import KEY as WEBSITE
from app.research.sources.website import research_http
from app.research.store import ResearchStore

ReadCompany = Callable[[int], CompanyContext | None]
ReadCities = Callable[[int], Sequence[CityConfig]]


def company_reader(session_factory: sessionmaker[Session]) -> ReadCompany:
    """Reads name, website and sites from the live records, and never writes there."""
    def read(company_id: int) -> CompanyContext | None:
        with session_factory() as session:
            row = session.execute(select(Company.name, Company.website, Company.legal_name).where(Company.id == company_id)).one_or_none()
            if row is None:
                return None
            places = session.execute(
                select(CompanyLocation.city, CompanyLocation.postal_code, CompanyLocation.street)
                .where(CompanyLocation.company_id == company_id, CompanyLocation.city.is_not(None)).order_by(CompanyLocation.id)).all()
        return CompanyContext(row.name, (row.website or "").strip(), row.legal_name, tuple(Site(*p) for p in places))
    return read


def city_reader(session_factory: sessionmaker[Session], cities: Sequence[CityConfig]) -> ReadCities:
    """The configured cities whose search radius holds a site of the company."""
    def read(company_id: int) -> list[CityConfig]:
        with session_factory() as session:
            points = session.execute(
                select(CompanyLocation.latitude, CompanyLocation.longitude)
                .where(CompanyLocation.company_id == company_id, CompanyLocation.latitude.is_not(None), CompanyLocation.longitude.is_not(None))).all()
        return [c for c in cities if any(within_radius(lat, lon, c.latitude, c.longitude, c.search_radius_km) for lat, lon in points)]
    return read


def _required(read: ReadCompany, company_id: int) -> CompanyContext:
    company = read(company_id)
    if company is None:
        raise PermanentFailure("The company no longer exists")
    return company


class PlanStage:
    """Checks the current record and keeps a copy of it, so that a changed company is noticed."""

    name, uses_model = "plan", False

    def __init__(self, store: ResearchStore, read: ReadCompany) -> None:
        self._store, self._read = store, read

    def run(self, context: StageContext) -> StageOutcome:
        company = _required(self._read, context.company_id)
        rows = self._store.query("SELECT name, website FROM research_companies WHERE company_id = ?", (context.company_id,))
        changed = bool(rows) and (rows[0]["name"], rows[0]["website"] or "") != (company.name, company.website)

        def save(_: sqlite3.Connection) -> None:
            self._store.remember_company(context.company_id, company.name, company.website)

        return StageOutcome({"website": company.website or None, "changed_since_last_time": changed}, save)


class FetchStage:
    """Collects the documents. Each page is stored at once, and one that was read recently is not requested again."""

    name, uses_model = "fetch", False

    def __init__(
        self, store: ResearchStore, read: ReadCompany, http: HttpConfig, config: ResearchConfig, *, live_db: Path | None = None, **http_options,
    ) -> None:
        self._store, self._read, self._config, self._live_db = store, read, config, live_db
        self._current = threading.local()  # one client for all workers, but each worker stops for its own job
        # Collections that lack only a register, by job and company. Lost in a restart, which costs a few repeated requests.
        self._incomplete: dict[tuple[int, int], CollectionReport] = {}
        self._http: PoliteHttp = research_http(http, store, should_stop=lambda: self._current.should_stop(), one_per_host=True, **http_options)

    def run(self, context: StageContext) -> StageOutcome:
        company = _required(self._read, context.company_id)
        self._current.should_stop = context.should_stop
        self._http.forget_unreadable_robots()
        live = LiveCache(self._live_db) if self._live_db is not None and self._live_db.is_file() else None
        earlier = self._incomplete.pop((context.job_id, context.company_id), None) if context.attempt > 1 else None
        try:
            sources = build_sources(self._http, self._store, self._config, live=live)
            if not company.website:
                sources = [s for s in sources if s.info.key != WEBSITE]
            if earlier is not None:  # the website was read already: do not ask it for its missing pages again
                missing = dict(earlier.failed_sources)
                sources = [s for s in sources if s.info.key in missing]
            report = collect(self._store, sources, context.company_id, company, self._config.budget, report=earlier)
        finally:
            if live is not None:
                live.close()
        self._judge(report, context)
        return StageOutcome(_result(report))

    def _judge(self, report: CollectionReport, context: StageContext) -> None:
        """A refusal or a missing page is a result. Only a site or source that did not answer is asked again, and only
        the website is indispensable: without a register the job goes on after the last attempt."""
        failed = dict(report.failed_sources)
        if WEBSITE in failed:
            raise TemporaryFailure(f"website: {failed[WEBSITE]}")
        if report.home is not None and report.home.temporary:
            raise TemporaryFailure(f"The website does not answer: {report.home.status_reason}")
        if failed and not context.last_attempt:
            self._incomplete[context.job_id, context.company_id] = report
            raise TemporaryFailure("; ".join(f"{key}: {reason}" for key, reason in failed.items()))

    def close(self) -> None:
        self._http.close()


class SearchStage:
    """Looks outside the company's website: its job portal, sites about its city, open indexes, and for a company without
    a known website, a proven proposal. Answers and pages are kept one by one, so a repetition asks only for the rest."""

    name, uses_model = "search", False

    def __init__(
        self, store: ResearchStore, read: ReadCompany, cities: ReadCities, http: HttpConfig, config: ResearchConfig, *,
        live_db: Path | None = None, **http_options,
    ) -> None:
        self._store, self._read, self._cities, self._config, self._live_db = store, read, cities, config, live_db
        self._current = threading.local()
        self._http: PoliteHttp = research_http(http, store, should_stop=lambda: self._current.should_stop(), one_per_host=True, **http_options)

    def _twins(self, company_id: int, company: CompanyContext) -> list[Candidate]:
        """The websites of companies with the same name and place."""
        if company.website or self._live_db is None or not self._live_db.is_file():
            return []
        found = match_websites(read_companies(self._live_db), self._config.shared_hosts)
        return [Candidate(p.url, METHOD) for p in found if p.company_id == company_id]

    def run(self, context: StageContext) -> StageOutcome:
        company = _required(self._read, context.company_id)
        self._current.should_stop = context.should_stop
        self._http.forget_unreadable_robots()
        sources = build_search_sources(
            self._http, self._store, self._config, self._config.budget, self._cities(context.company_id), self._twins(context.company_id, company))
        report = collect(self._store, sources, context.company_id, company, self._config.budget)
        if report.failed_sources and not context.last_attempt:
            raise TemporaryFailure("; ".join(f"{key}: {reason}" for key, reason in report.failed_sources))
        proposed = self._store.query("SELECT url, method, evidence FROM website_proposals WHERE company_id = ?", (context.company_id,))
        result = _result(report)
        del result["home"]
        return StageOutcome(result | {
            "not_this_company": len(report.unmatched), "sources": [s.info.key for s in sources],
            "proposed_websites": [] if company.website else [dict(row) for row in proposed]})

    def close(self) -> None:
        self._http.close()


def _result(report: CollectionReport) -> dict[str, object]:
    home = report.home
    return {
        "read": report.read, "unchanged": report.unchanged, "duplicates": report.duplicates,
        "unread": dict(Counter(status for _, status, _ in report.unread)),
        "home": {"status": home.status, "reason": home.status_reason} if home else None,
        "failed_sources": dict(report.failed_sources),
    }


def build_stages(
    store: ResearchStore, session_factory: sessionmaker[Session], http: HttpConfig, config: ResearchConfig, *, live_db: Path | None = None,
    cities: Sequence[CityConfig] = (), provider: ProviderFactory | None = None,
    scorer: Scorer | None = None,
) -> list[Stage]:
    """`provider` builds the client of the AI runtime. Without it the facts are read by rule only. Without `scorer` no score is calculated."""
    read = company_reader(session_factory)
    return [
        PlanStage(store, read), FetchStage(store, read, http, config, live_db=live_db),
        SearchStage(store, read, city_reader(session_factory, cities), http, config, live_db=live_db),
        ExtractStage(store, read, config.intelligence, provider),
        ResolveStage(store, live_reader(session_factory), config.intelligence),
        *([ScoreStage(scorer)] if scorer else []),
    ]
