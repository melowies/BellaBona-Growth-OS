"""Research jobs as the application offers them: the limits, the one open research database and its workers."""

from __future__ import annotations

from datetime import datetime

import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai import ProviderHealth, check_health, create_provider
from app.ai.base import AIProvider
from app.core.config_loader import config_for_settings
from app.core.errors import ConfigurationError, GrowthOSError, InvalidRequestError, NotFoundError, UnavailableError
from app.core.logging import get_logger
from app.db.base import utc_now
from app.db.models.campaign import Campaign
from app.db.models.company import Company
from app.discovery.config import load_discovery_config
from app.discovery.normalize import canonical_domain, registrable_domain
from app.discovery.runner import DiscoveryManager
from app.research.city import Candidates, CityResearch, is_active
from app.research.config import ResearchConfig, load_research_config
from app.research.display import plain_tree
from app.research.export import export_file, read_companies
from app.research.jobs import JobRunner, Stage
from app.research.process_lock import ProcessLock
from app.research.ranking import placed, rank, same_company_reader
from app.research.queue import ACTIVE, PAUSED, SEARCHING, JobQueue
from app.research.recheck import Doubt, recheck
from app.research.resolve_stage import live_reader
from app.research.results import read_results
from app.research.score_stage import Scorer, profile_reader
from app.research.scoring_config import ESTIMATED_FIT, ICP_MATCH, load_scoring_rules
from app.research.stages import build_stages, company_reader
from app.research.store import ResearchStore, research_db_path
from app.settings import Settings

logger = get_logger("app.research.service")

HEALTH_SECONDS = 10.0  # the page asks every two seconds, the runtime need not be asked as often
SEARCH_CHECK_SECONDS = 1.0
# Seconds per company while too few were measured: docs/phase4/capacity.md, section 3, for about 10 documents.
PROJECTED_SECONDS = (190, 275)
StageFactory = Callable[[ResearchStore], Sequence[Stage]]


class _Open:
    """The open research database with everything that works on it."""

    def __init__(self, service: ResearchService) -> None:
        self.lock = ProcessLock(service.path)
        self.store: ResearchStore | None = None
        self.stages: Sequence[Stage] = ()
        try:
            self.store = ResearchStore(service.path, live_db=service.settings.sqlite_path())
            self.queue = JobQueue(self.store)
            self.scorer = service.scorer(self.store)
            self.stages = service.stage_factory(self.store)
            self.runner = JobRunner(self.queue, self.stages, health=service.ask_runtime)
            if stopped := self.queue.recover():
                logger.warning("Paused %d research job(s) that were active when the application stopped", stopped)
            try:
                self.scorer.check_version()
            except ConfigurationError as exc:  # research goes on, only scoring refuses until this is corrected
                logger.error("Scores are not available: %s", exc.message)
            self.runner.start()
        except BaseException:
            self._release()
            raise

    def close(self) -> None:
        if not self.runner.close():
            logger.warning("A research worker is still busy; its unfinished stage will be repeated")
        try:
            self.queue.recover()
        finally:
            self._release()

    def _release(self) -> None:
        for stage in self.stages:
            if (close := getattr(stage, "close", None)) is not None:
                close()
        if self.store is not None:
            self.store.close()
        self.lock.close()


class ResearchService:
    """Opens the research database when it is first needed, so that a problem with it never affects other pages."""

    def __init__(
        self, session_factory: sessionmaker[Session], settings: Settings, *, stage_factory: StageFactory | None = None,
        health: Callable[[], ProviderHealth] | None = None, discovery: DiscoveryManager | None = None,
    ) -> None:
        self.settings = settings
        self.path = research_db_path(settings)
        self.stage_factory = stage_factory or self._default_stages
        self.ask_runtime = health or (lambda: check_health(config_for_settings(settings).providers, settings))
        self._session_factory = session_factory
        self._opened: _Open | None = None
        self._lock = threading.Lock()
        self._health_lock = threading.Lock()
        self._health: tuple[float, ProviderHealth] | None = None
        self._discovery = discovery
        self._closing = threading.Event()
        self._followers: dict[int, threading.Thread] = {}
        self._doubts: dict[int, tuple[object, dict[int, Doubt]]] = {}

    @property
    def config(self) -> ResearchConfig:
        return load_research_config(self.settings)

    def scorer(self, store: ResearchStore) -> Scorer:
        return Scorer(
            store, live_reader(self._session_factory), profile_reader(self._session_factory, load_discovery_config(self.settings)), self.config.intelligence,
            load_scoring_rules(self.settings))

    def _default_stages(self, store: ResearchStore) -> Sequence[Stage]:
        return build_stages(
            store, self._session_factory, load_discovery_config(self.settings).http, self.config, live_db=self.settings.sqlite_path(),
            cities=config_for_settings(self.settings).cities.cities,
            provider=lambda should_stop: create_provider(config_for_settings(self.settings).providers, self.settings, should_stop=should_stop),
            scorer=self.scorer(store))

    # ---------------------------------------------------------------- lifecycle
    def _open(self) -> _Open:
        with self._lock:
            if self._opened is None:
                try:
                    self._opened = _Open(self)
                except (ConfigurationError, sqlite3.Error, OSError) as exc:
                    raise UnavailableError(f"The research database cannot be used: {exc}") from exc
            return self._opened

    def _existing(self) -> _Open | None:
        """None if nothing was ever researched: looking must not create a database."""
        return self._open() if self._opened is not None or self.path.is_file() else None

    def recover(self) -> None:
        """At application start: pause what was active. Never raises, because everything else works without research."""
        try:
            self._existing()
        except GrowthOSError as exc:
            logger.error("Research is not available: %s", exc.message)

    def close(self) -> None:
        self._closing.set()
        for thread in list(self._followers.values()):
            thread.join(5)
        with self._lock:
            opened, self._opened = self._opened, None
            if opened is not None:
                opened.close()

    # ----------------------------------------------------------------- commands
    def start(self, company_ids: Sequence[int], options: dict[str, object] | None = None) -> dict[str, object]:
        ids = list(dict.fromkeys(company_ids))
        limit = self.config.max_companies_per_job
        if not ids:
            raise InvalidRequestError("Choose at least one company")
        if len(ids) > limit:
            raise InvalidRequestError(f"{len(ids)} companies are more than the limit of {limit} per job", code="batch_limit")
        with self._session_factory() as session:
            known = {r.id: r for r in session.execute(select(Company.id, Company.name, Company.website).where(Company.id.in_(ids)))}
        if missing := [i for i in ids if i not in known]:
            raise InvalidRequestError(f"Unknown companies: {', '.join(map(str, missing))}")
        opened = self._open()
        job_id = opened.queue.create([(i, known[i].name, (known[i].website or "").strip()) for i in ids], opened.runner.first_stage, options)
        opened.runner.wake()
        return self._view(opened, job_id)

    @property
    def cities(self) -> CityResearch:
        if self._discovery is None:
            raise UnavailableError("The search for companies is not available")
        return CityResearch(self._session_factory, config_for_settings(self.settings), self._discovery)

    def candidates(self, city: str) -> Candidates:
        """The companies of a city that would be researched next, best first."""
        opened = self._existing()
        return self.cities.candidates(city, opened.queue.researched() if opened else ())

    def start_city(self, city: str, count: int, *, search: bool = False) -> dict[str, object]:
        """One job over the next companies of a city. With `search`, new companies are looked for first."""
        limit = self.config.max_companies_per_job
        if count > limit:
            raise InvalidRequestError(f"{count} companies are more than the limit of {limit} per job", code="batch_limit")
        cities = self.cities
        place = cities.city(city)
        about = {"city": place.key, "city_name": place.name, "count": count}
        opened = self._open()
        if not search:
            companies = self.candidates(place.key).companies[:count]
            if not companies:
                opened.queue.refuse_second()  # the more useful reason
                raise InvalidRequestError(f"No company left to research in {place.name}. Search for new companies first", code="nothing_left")
            job_id = opened.queue.create(companies, opened.runner.first_stage, about)
            opened.runner.wake()
            return self._view(opened, job_id)
        # The job comes first: it blocks a second click, and a restart finds it.
        job_id = opened.queue.create((), opened.runner.first_stage, about, state=SEARCHING)
        try:
            run_id, own = cities.search(place.key)
        except BaseException:
            opened.queue.cancel(job_id)
            raise
        opened.queue.set_options(job_id, search_id=run_id, own_search=own)
        if opened.queue.state(job_id) != SEARCHING and own:  # cancelled in between
            cities.stop_search(run_id)
        self._follow(opened, job_id)
        return self._view(opened, job_id)

    def _follow(self, opened: _Open, job_id: int) -> None:
        thread = threading.Thread(target=self._wait_for_search, args=(opened, job_id), name=f"research-city-{job_id}", daemon=True)
        self._followers = {n: t for n, t in self._followers.items() if t.is_alive()} | {job_id: thread}
        thread.start()

    def _wait_for_search(self, opened: _Open, job_id: int) -> None:
        """Gives the job its companies once the search has ended."""
        while not self._closing.is_set():
            try:
                if opened.queue.state(job_id) != SEARCHING:
                    return
                if self._fill(opened, job_id):
                    opened.runner.wake()
                    return
            except Exception:  # the job must not stay in this state without a word
                if self._closing.is_set():
                    return
                logger.exception("Could not take over the companies found for research job %d; trying again", job_id)
                self._closing.wait(5 * SEARCH_CHECK_SECONDS)
            self._closing.wait(SEARCH_CHECK_SECONDS)

    def _fill(self, opened: _Open, job_id: int) -> bool:
        options = opened.queue.options(job_id)
        state, error = self.cities.search_state(options.get("search_id"))
        if is_active(state):
            return False
        if state == "cancelled":
            opened.queue.set_options(job_id, note="search_cancelled")
            opened.queue.cancel(job_id)
            return True
        companies = self.candidates(str(options["city"])).companies[: int(options["count"])]
        note = f"search_{state}" if state in ("failed", "interrupted") else None
        if error and state == "failed":
            opened.queue.set_options(job_id, search_error=error)
        opened.queue.fill(job_id, companies, opened.runner.first_stage, note)
        return True

    def _change(self, job_id: int, change: Callable[[JobQueue], object]) -> dict[str, object]:
        opened = self._existing()
        if opened is None:
            raise NotFoundError(f"Research job {job_id} does not exist")
        change(opened.queue)
        opened.runner.wake()
        return self._view(opened, job_id)

    def pause(self, job_id: int) -> dict[str, object]:
        return self._change(job_id, lambda queue: queue.pause(job_id))

    def resume(self, job_id: int) -> dict[str, object]:
        opened = self._existing()
        before = opened.queue.state(job_id) if opened else None
        view = self._change(job_id, lambda queue: queue.resume(job_id))
        if before == PAUSED and view["state"] == SEARCHING:
            self._follow(opened, job_id)
        return view

    def cancel(self, job_id: int) -> dict[str, object]:
        opened = self._existing()
        searching = opened is not None and opened.queue.state(job_id) == SEARCHING
        view = self._change(job_id, lambda queue: queue.cancel(job_id))
        if searching and (options := opened.queue.options(job_id)).get("own_search"):
            self.cities.stop_search(int(options["search_id"]))
        return view

    def retry(self, job_id: int, company_id: int) -> dict[str, object]:
        return self._change(job_id, lambda queue: queue.retry(job_id, company_id))

    # ----------------------------------------------------------------- progress
    def _view(self, opened: _Open, job_id: int) -> dict[str, object]:
        view = opened.queue.job(job_id)
        if view["state"] == SEARCHING:
            view["search_step"] = self.cities.search_progress(view["options"].get("search_id"))
        remaining = opened.queue.remaining_seconds(job_id, opened.runner.lanes) if view["state"] in ACTIVE else None
        left = None
        if view["state"] in ACTIVE and (open_now := sum(view["counts"][s] for s in ("waiting", "working", "blocked"))):
            left = _span(remaining, open_now)
        return view | {"remaining_seconds": remaining, "time_left": left, "elapsed": _elapsed(view)}

    def estimate(self, count: int) -> dict[str, object]:
        """The expected time for so many companies: from measured times, otherwise from the projection."""
        opened = self._existing()
        lanes = opened.runner.lanes if opened else {}
        return _span(opened.queue.estimate(dict.fromkeys(lanes, count), lanes) if opened else None, count)

    def last_of(self, company_id: int) -> dict[str, object] | None:
        """The latest job of a company, or None if there was none."""
        opened = self._existing()
        return opened.queue.last_of(company_id) if opened else None

    def job(self, job_id: int) -> dict[str, object]:
        opened = self._existing()
        if opened is None:
            raise NotFoundError(f"Research job {job_id} does not exist")
        return self._view(opened, job_id)

    def jobs(self) -> list[dict[str, object]]:
        opened = self._existing()
        return opened.queue.jobs() if opened else []

    # ------------------------------------------------------------------- scores
    def score(self, company_id: int) -> dict[str, object] | None:
        """The proposed score as it was last calculated, or None if the company was never researched."""
        opened = self._existing()
        return opened.scorer.current(company_id) if opened else None

    def ranking(self, *, recalculate: bool = False, city: str | None = None) -> dict[str, object]:
        """The Top 10 for today. Scores of an earlier day or of older rules are calculated again first, all of them if
        `recalculate`, for example after a change of a company record."""
        opened = self._existing()
        if opened is None:
            return rank([], load_scoring_rules(self.settings)) | {"calculated": 0, "calculated_for": utc_now().date().isoformat()}
        done = opened.scorer.refresh(everything=recalculate)
        entries = self._of_city(opened.scorer.all_current(), city)
        suitable = [int(e["company_id"]) for e in entries if opened.scorer.rules.ranked(str(e["state"]))]
        return rank(entries, opened.scorer.rules, same_company_reader(self._session_factory, opened.store)(suitable)) | {
            "calculated": done, "calculated_for": opened.scorer.today().isoformat()}

    def best_match(self, city: str | None) -> int | None:
        """The company on rank 1 by the stored scores, without bringing them to today as `ranking` does."""
        opened = self._existing()
        if opened is None:
            return None
        entries = self._of_city(opened.scorer.all_current(), city)
        suitable = [int(e["company_id"]) for e in entries if opened.scorer.rules.ranked(str(e["state"]))]
        top = rank(entries, opened.scorer.rules, same_company_reader(self._session_factory, opened.store)(suitable))["top"]
        return int(top[0]["company_id"]) if top else None

    def _of_city(self, entries: list, city: str | None) -> list:
        """The entries of the companies that belong to the campaign of a city. Without a city, all of them."""
        if city is None:
            return entries
        with self._session_factory() as session:
            mine = set(session.scalars(select(Company.id).join(Campaign, Company.campaign_id == Campaign.id).where(Campaign.city == city)))
        return [e for e in entries if int(e["company_id"]) in mine]

    def researched_cities(self) -> list[str]:
        """Keys of the cities that have researched companies."""
        opened = self._existing()
        if opened is None:
            return []
        ids = [int(e["company_id"]) for e in opened.scorer.all_current()]
        with self._session_factory() as session:
            return sorted(set(session.scalars(select(Campaign.city).join(Company, Company.campaign_id == Campaign.id).where(Company.id.in_(ids)))))

    def matched_companies(self) -> list[int]:
        """Companies whose sources confirm the ICP. These are proposals: the company record changes only when a person accepts the facts."""
        opened = self._existing()
        if opened is None:
            return []
        # The stored scores, not recalculated here: Overview must stay quick. The Research page brings them to today.
        return [int(e["company_id"]) for e in opened.scorer.all_current() if e["state"] == ICP_MATCH]

    def list_view(self) -> dict[int, dict[str, object]]:
        """By company, what research proposes, for the company list: stored score, headcount at the site and food offer."""
        opened = self._existing()
        if opened is None:
            return {}
        tiers = {ICP_MATCH: 3, ESTIMATED_FIT: 2, "needs_research": 1}
        labels = load_scoring_rules(self.settings).file.states
        found: dict[int, dict[str, object]] = {}
        for entry in opened.scorer.all_current():
            state = str(entry["state"])
            found[int(entry["company_id"])] = {
                "fit": (tiers.get(state, 0), float(entry["total"] or 0)), "state": state,
                "label": labels[state].label if state in labels else state, "total": f"{entry['total'] or 0:g}", "site": None, "meals": None}
        for row in opened.store.query(
                "SELECT company_id, field, value, state FROM facts WHERE field IN ('site_headcount', 'meals') AND value IS NOT NULL ORDER BY as_of, id"):
            if row["company_id"] in found and row["state"] not in ("unknown", "expired", "contested"):
                found[row["company_id"]]["site" if row["field"] == "site_headcount" else "meals"] = row["value"]
        return found

    def fit_counts(self, city: str | None) -> dict[str, object]:
        """What research found for one campaign, from the stored scores: how many were researched and which of them fit,
        confirmed by sources or with an estimated headcount."""
        opened = self._existing()
        entries = self._of_city(opened.scorer.all_current(), city) if opened else []
        confirmed = [int(e["company_id"]) for e in entries if e["state"] == ICP_MATCH]
        estimated = [int(e["company_id"]) for e in entries if e["state"] == ESTIMATED_FIT]
        return {"researched": len(entries), "confirmed": len(confirmed), "estimated": len(estimated), "ids": confirmed + estimated}

    def results(self, company_id: int) -> dict[str, object]:
        """Facts, sources and score of one company for today and for its live record as it is now. `results` is None if it was
        never researched. `score_problem` says why there is no score although there are facts."""
        opened = self._existing()
        if opened is None:
            return {"results": None, "score": None, "score_problem": None, "last": None}
        problem = None
        try:
            facts = opened.scorer.update(company_id)
        except ConfigurationError as exc:  # changed rules without a new version: the facts do not depend on them
            problem = exc.message
            facts = opened.scorer.facts(company_id) if opened.scorer.is_researched(company_id) else None
        last = opened.queue.last_of(company_id)
        found = read_results(opened.store, company_id, facts)
        return {"results": found if last or facts is not None or found.pages else None, "score": None if problem else plain_tree(opened.scorer.current(company_id)),
                "score_problem": problem, "last": last}

    def doubts(self, company_id: int, finding_ids: Collection[int]) -> dict[int, Doubt]:
        """By finding, why it may not be about this company or this site: judged by today's rules and today's company record."""
        opened, company = self._existing(), company_reader(self._session_factory)(company_id)
        if opened is None or company is None or not finding_ids:
            return {}
        rows = opened.store.query("SELECT website FROM research_companies WHERE company_id = ?", (company_id,))
        then, now = (registrable_domain(canonical_domain(w)) for w in (rows[0]["website"] if rows else None, company.website))
        if then and now and then != now:
            return dict.fromkeys(finding_ids, Doubt(f"the company was researched under {then}, and its website is now {now}"))
        # Reading the pages again takes up to half a second. The answer is kept while pages, findings and record are the same.
        latest = opened.store.query("SELECT max(id) AS id, count(*) AS n FROM documents WHERE company_id = ?", (company_id,))[0]
        basis, kept = (company, frozenset(finding_ids), latest["id"], latest["n"], self.config.intelligence), self._doubts.get(company_id)
        if kept is None or kept[0] != basis:
            kept = basis, recheck(opened.store, company, self.config.intelligence, finding_ids)
            self._doubts[company_id] = kept
        return dict(kept[1])

    def export(self, city: str | None = None) -> tuple[str, str]:
        """Name and content of a CSV file with every researched company, ranked ones first."""
        opened = self._existing()
        labels = {i.key: i.label_en for i in config_for_settings(self.settings).industries.industries}
        if opened is None:
            return export_file([], {}, {}, load_scoring_rules(self.settings), utc_now().date().isoformat())
        opened.scorer.refresh()
        entries, rules = self._of_city(opened.scorer.all_current(), city), opened.scorer.rules
        suitable = [int(e["company_id"]) for e in entries if rules.ranked(str(e["state"]))]
        ranks = {int(e["company_id"]): e for e in placed(entries, rules, same_company_reader(self._session_factory, opened.store)(suitable))}
        companies = read_companies(self._session_factory, opened.store, opened.scorer.profile, [int(e["company_id"]) for e in entries], labels)
        return export_file(entries, companies, ranks, rules, opened.scorer.today().isoformat())

    def runtime(self) -> ProviderHealth:
        return self._runtime_health()

    def spare_model(self, timeout_seconds: float, max_retries: int) -> Callable[[], AIProvider] | None:
        """The local model for work beside research, or None while it is missing or a research job is using it."""
        if not self.runtime().ok:
            return None
        try:
            job = self.status()["active_job"]
        except GrowthOSError:
            job = None
        if job and job["state"] == "running":
            return None
        providers = config_for_settings(self.settings).providers
        local = providers.local.model_copy(update={"timeout_seconds": timeout_seconds, "max_retries": max_retries})
        return lambda: create_provider(providers.model_copy(update={"local": local}), self.settings)

    def status(self) -> dict[str, object]:
        opened = self._existing()
        active = opened.queue.active() if opened else None
        health = self._runtime_health()
        return {
            "active_job": {"id": active["id"], "state": active["state"], "reason": active["reason"]} if active else None,
            "max_companies_per_job": self.config.max_companies_per_job,
            "ai_runtime": {"status": health.status.value, "model": health.model, "detail": health.detail},
        }

    def _runtime_health(self) -> ProviderHealth:
        with self._health_lock:
            if self._health is None or time.monotonic() - self._health[0] > HEALTH_SECONDS:
                self._health = time.monotonic(), self.ask_runtime()
            return self._health[1]


def _elapsed(view: dict[str, object]) -> str | None:
    """How long a job has run, "4:05", or None before it started."""
    start = view.get("started_at") or view.get("created_at")
    if not start:
        return None
    end = datetime.fromisoformat(str(view["finished_at"])) if view.get("finished_at") else utc_now()
    begin = datetime.fromisoformat(str(start))
    seconds = max(int((end.replace(tzinfo=None) - begin.replace(tzinfo=None)).total_seconds()), 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


def _span(measured: dict[str, int] | None, count: int) -> dict[str, object]:
    low, high = (measured["low"], measured["high"]) if measured else (count * s for s in PROJECTED_SECONDS)
    return {"low": low, "high": high, "measured": measured is not None}
