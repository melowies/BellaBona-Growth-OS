"""Asynchronous discovery job manager.

One background thread per run. All progress shown in the UI is derived from what this thread really
did: events are written when work happens and counters are updated from real results. Nothing in
here sleeps to simulate activity.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_loader import AppConfig
from app.core.logging import get_logger
from app.db.base import utc_now
from app.db.models import AutomationRun, Campaign, Company
from app.db.models.discovery import DiscoveryEvent, DiscoveryRun, DiscoveryRunCompany
from app.db.models.enums import AutomationRunStatus
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import CityResolver
from app.discovery.http import DiscoveryInterrupted, PoliteHttp
from app.discovery.normalize import normalize_city
from app.discovery.pipeline import (
    Criteria,
    Deduper,
    Dropped,
    Group,
    Persister,
    Prepared,
    prepare,
)
from app.discovery.providers.base import DiscoveryProvider, ProviderContext
from app.discovery.types import ProviderUnavailable
from app.discovery.website import WebsiteVerifier
from app.settings import Settings

logger = get_logger("app.discovery")

ACTIVE_STATUSES = {"queued", "running", "pausing", "paused", "cancelling"}
SAVE_BATCH = 25
# Record funnel, per provider and summed per run (all values are counts of *records* except where noted):
#   raw = out_of_radius + dropped_invalid + discarded + duplicates + groups
#   groups (distinct company visits) = inserted + updated + revisits + deferred   [run level; ledger based]
FUNNEL_KEYS = ("raw", "out_of_radius", "dropped_invalid", "discarded", "excluded_records", "kept", "duplicates", "groups", "deferred")
RUN_ONLY_KEYS = (
    "inserted", "updated", "revisits", "failed_requests", "locations_added", "evidence_added", "websites_checked",
    "websites_reachable", "imprints_read", "employee_counts_found", "websites_deferred",
)
COUNTER_KEYS = FUNNEL_KEYS + RUN_ONLY_KEYS


def default_providers(cfg: DiscoveryConfig) -> dict[str, DiscoveryProvider]:
    from app.discovery.providers.overpass import OverpassProvider
    from app.discovery.providers.wikidata import WikidataProvider

    registry: dict[str, DiscoveryProvider] = {}
    for provider in (OverpassProvider(), WikidataProvider()):
        settings = cfg.providers.get(provider.key)
        if settings and settings.enabled:
            registry[provider.key] = provider
    return registry


class RunControl:
    """In-memory control flags for one run."""

    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self._resume = threading.Event()
        self._resume.set()
        self.pause_requested = False
        self.thread: threading.Thread | None = None

    def request_pause(self) -> None:
        self.pause_requested = True
        self._resume.clear()

    def resume(self) -> None:
        self.pause_requested = False
        self._resume.set()

    def cancel(self) -> None:
        self.cancelled.set()
        self._resume.set()

    def wait_if_paused(self, on_pause: Callable[[], None], on_resume: Callable[[], None]) -> None:
        if self.cancelled.is_set():
            raise DiscoveryInterrupted()
        if not self._resume.is_set():
            on_pause()
            while not self._resume.wait(0.2):
                if self.cancelled.is_set():
                    break
            if self.cancelled.is_set():
                raise DiscoveryInterrupted()
            on_resume()


class DiscoveryManager:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings,
        app_config: AppConfig,
        discovery_config: DiscoveryConfig,
        *,
        provider_factory: Callable[[DiscoveryConfig], dict[str, DiscoveryProvider]] | None = None,
        http_factory: Callable[..., PoliteHttp] | None = None,
        website_enabled: bool = True,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.app_config = app_config
        self.cfg = discovery_config
        self.provider_factory = provider_factory or default_providers
        self.http_factory = http_factory
        self.website_enabled = website_enabled
        self._controls: dict[int, RunControl] = {}
        self._lock = threading.RLock()

    # ----------------------------------------------------------------- lifecycle
    def mark_orphans(self) -> int:
        """Runs left active by a previous process cannot continue: mark them interrupted."""
        with self.session_factory() as session:
            runs = list(session.scalars(select(DiscoveryRun).where(DiscoveryRun.status.in_(ACTIVE_STATUSES))))
            for run in runs:
                run.status = "interrupted"
                run.finished_at = utc_now()
                run.error_summary = (run.error_summary or "") + "The application stopped while this run was active. Saved companies were kept."
                self._append_event(session, run.id, "The application restarted while this run was active; run marked interrupted. Saved companies were kept.", level="warning")
            session.commit()
            return len(runs)

    def control(self, run_id: int) -> RunControl | None:
        with self._lock:
            return self._controls.get(run_id)

    def is_active(self, run_id: int) -> bool:
        ctl = self.control(run_id)
        return bool(ctl and ctl.thread and ctl.thread.is_alive())

    def join(self, run_id: int, timeout: float | None = None) -> bool:
        ctl = self.control(run_id)
        if ctl and ctl.thread:
            ctl.thread.join(timeout)
            return not ctl.thread.is_alive()
        return True

    # ------------------------------------------------------------------- commands
    def start(self, run_id: int, *, only_providers: list[str] | None = None) -> None:
        control = RunControl()
        with self._lock:
            if run_id in self._controls and self.is_active(run_id):
                raise RuntimeError("Run is already active")
            self._controls[run_id] = control
        thread = threading.Thread(
            target=self._execute, args=(run_id, control, only_providers), name=f"discovery-{run_id}", daemon=True
        )
        control.thread = thread
        thread.start()

    def pause(self, run_id: int) -> bool:
        ctl = self.control(run_id)
        if not ctl or not self.is_active(run_id):
            return False
        with self.session_factory() as session:
            run = session.get(DiscoveryRun, run_id)
            if run and run.status == "running":
                run.status = "pausing"
                session.commit()
        ctl.request_pause()
        return True

    def resume(self, run_id: int) -> bool:
        ctl = self.control(run_id)
        if not ctl or not self.is_active(run_id):
            return False
        ctl.resume()
        return True

    def cancel(self, run_id: int) -> bool:
        ctl = self.control(run_id)
        if not ctl or not self.is_active(run_id):
            return False
        # Record the intent first: the worker writes the final "cancelled" status as soon as it notices.
        with self.session_factory() as session:
            run = session.get(DiscoveryRun, run_id)
            if run and run.status in {"running", "pausing", "paused", "queued"}:
                run.status = "cancelling"
                session.commit()
        ctl.cancel()
        return True

    def retry_failed(self, run_id: int, *, include_deferred: bool = False) -> list[str]:
        """Re-run only the sources that failed or were partial (and, on request, those with deferred records).

        Saved results are kept and extended; successful HTTP responses come from the cache, not the network."""
        with self.session_factory() as session:
            run = session.get(DiscoveryRun, run_id)
            if run is None or run.status in ACTIVE_STATUSES:
                return []
            failed = [
                k for k, v in (run.providers or {}).items()
                if v.get("status") in {"failed", "partial", "cancelled"} or (include_deferred and (v.get("funnel") or {}).get("deferred"))
            ]
            if not failed:
                return []
            run.status = "queued"
            run.finished_at = None
            self._append_event(session, run_id, f"Retrying incomplete sources: {', '.join(failed)}", phase="querying_sources")
            session.commit()
        self.start(run_id, only_providers=failed)
        return failed

    # ------------------------------------------------------------------- events
    @staticmethod
    def _append_event(
        session: Session, run_id: int, message: str, *, level: str = "info", phase: str | None = None,
        provider: str | None = None, data: dict | None = None,
    ) -> None:
        last = session.scalar(
            select(DiscoveryEvent.seq).where(DiscoveryEvent.run_id == run_id).order_by(DiscoveryEvent.seq.desc()).limit(1)
        )
        session.add(DiscoveryEvent(
            run_id=run_id, seq=(last or 0) + 1, at=utc_now(), level=level, phase=phase, provider=provider,
            message=message, data=data,
        ))

    # ------------------------------------------------------------------ execution
    def _execute(self, run_id: int, control: RunControl, only_providers: list[str] | None) -> None:
        try:
            _RunExecution(self, run_id, control, only_providers).run()
        except Exception as exc:  # last-resort guard: never leave a run stuck in "running"
            logger.exception("Discovery run %s crashed", run_id)
            with self.session_factory() as session:
                run = session.get(DiscoveryRun, run_id)
                if run is not None:
                    run.status = "failed"
                    run.finished_at = utc_now()
                    run.error_summary = f"Unexpected error: {type(exc).__name__}: {exc}"[:500]
                    self._append_event(session, run_id, f"Run failed unexpectedly: {type(exc).__name__}: {exc}", level="error")
                    session.commit()


class _RunExecution:
    def __init__(self, manager: DiscoveryManager, run_id: int, control: RunControl, only: list[str] | None) -> None:
        self.m = manager
        self.run_id = run_id
        self.control = control
        self.only = only
        self.cfg = manager.cfg
        self.sf = manager.session_factory
        self._seq = 0
        self._t0 = time.monotonic()
        self._elapsed_base = 0.0
        self._segment_start = time.monotonic()
        self._paused_since: float | None = None
        self.counters: dict[str, Any] = {k: 0 for k in COUNTER_KEYS}
        self.counters["exclusion_reasons"] = {}
        self.counters["exclusion_categories"] = {}
        self.ledger: dict[int, str] = {}
        self.active_ids: set[int] = set()
        self.provider_state: dict[str, dict[str, Any]] = {}
        self.phase: str | None = None
        self.current_provider: str | None = None
        self.target_reached = False
        self.criteria = Criteria()
        self.http: PoliteHttp | None = None
        self._last_flush = 0.0
        self.automation_id: int | None = None

    # ------------------------------------------------------------- bookkeeping
    def elapsed(self) -> float:
        if self._paused_since is not None:
            return self._elapsed_base
        return self._elapsed_base + (time.monotonic() - self._segment_start)

    def _on_pause(self) -> None:
        self._elapsed_base += time.monotonic() - self._segment_start
        self._paused_since = time.monotonic()
        self.event("Search paused. Saved results are kept; resume to continue.", phase=self.phase, level="info")
        self.flush(status="paused", force=True)

    def _on_resume(self) -> None:
        self._segment_start = time.monotonic()
        self._paused_since = None
        self.event("Search resumed.", phase=self.phase)
        self.flush(status="running", force=True)

    def checkpoint(self) -> None:
        self.control.wait_if_paused(self._on_pause, self._on_resume)

    def event(self, message: str, *, level: str = "info", phase: str | None = None, provider: str | None = None, **data: Any) -> None:
        with self.sf() as session:
            DiscoveryManager._append_event(
                session, self.run_id, message, level=level, phase=phase or self.phase,
                provider=provider or self.current_provider, data=data or None,
            )
            session.commit()

    def _http_failures(self) -> int:
        if self.http is None:
            return 0
        return sum(self.http.stats_for(k).failures for k in list(self.provider_state) + ["nominatim"])

    def flush(self, *, status: str | None = None, force: bool = False, finished: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_flush < 0.4:
            return
        self._last_flush = now
        self.recompute()
        self.counters["failed_requests"] = self.counters.get("failed_requests_base", 0) + self._http_failures()
        with self.sf() as session:
            run = session.get(DiscoveryRun, self.run_id)
            if run is None:
                return
            run.counters = {k: v for k, v in self.counters.items()}
            run.providers = {k: dict(v) for k, v in self.provider_state.items()}
            run.phase = self.phase
            run.current_provider = self.current_provider
            run.elapsed_seconds = round(self.elapsed(), 2)
            run.target_reached = self.target_reached
            if status:
                run.status = status
            if finished:
                run.finished_at = utc_now()
            session.commit()

    def recompute(self) -> None:
        """Run-level funnel = sum of the per-provider funnels; inserted/updated come from the ledger."""
        for key in FUNNEL_KEYS:
            self.counters[key] = sum(int((v.get("funnel") or {}).get(key, 0)) for v in self.provider_state.values())
        inserted = sum(1 for o in self.ledger.values() if o == "inserted")
        updated = sum(1 for o in self.ledger.values() if o == "updated")
        self.counters["inserted"], self.counters["updated"] = inserted, updated
        self.counters["revisits"] = max(0, self.counters["groups"] - self.counters["deferred"] - inserted - updated)

    def _bump(self, key: str, n: int = 1) -> None:
        self.counters[key] = self.counters.get(key, 0) + n

    # --------------------------------------------------------------------- main
    def run(self) -> None:
        with self.sf() as session:
            run = session.get(DiscoveryRun, self.run_id)
            campaign = session.get(Campaign, run.campaign_id)
            self.criteria = Criteria.from_dict(run.criteria, self.cfg)
            center = (run.center_lat, run.center_lon)
            city_name, city_key = run.city_name, run.city_key
            campaign_id, country = campaign.id, campaign.country
            previous = run.counters or {}
            self.provider_state = {k: dict(v) for k, v in (run.providers or {}).items()}
            self.ledger = {r.company_id: r.outcome for r in session.scalars(select(DiscoveryRunCompany).where(DiscoveryRunCompany.run_id == run.id))}
            retrying = self.only is not None
            if retrying:
                self._elapsed_base = float(run.elapsed_seconds or 0.0)
                for key in RUN_ONLY_KEYS:
                    self.counters[key] = int(previous.get(key, 0))
                self.counters["exclusion_reasons"] = dict(previous.get("exclusion_reasons", {}))
                self.counters["exclusion_categories"] = dict(previous.get("exclusion_categories", {}))
                for key in self.only or []:  # the re-executed providers start their funnel from zero
                    if key in self.provider_state:
                        self.provider_state[key].pop("funnel", None)
                self.counters["failed_requests_base"] = int(previous.get("failed_requests", 0))
            if run.started_at is None:
                run.started_at = utc_now()
            run.status = "running"
            run.finished_at = None
            session.commit()
            auto = AutomationRun(
                job_name="company_discovery", campaign_id=campaign_id, status=AutomationRunStatus.RUNNING,
                started_at=utc_now(), is_simulated=False,
                run_metadata={"discovery_run_id": self.run_id, "city": city_name, "radius_km": self.criteria.radius_km},
            )
            session.add(auto)
            session.commit()
            self.automation_id = auto.id

        self._segment_start = time.monotonic()
        http_factory = self.m.http_factory or (lambda **kw: PoliteHttp(self.cfg.http, **kw))
        self.http = http_factory(session_factory=self.sf, should_stop=self.control.cancelled.is_set)
        status = "completed"
        error_summary: str | None = None
        try:
            self.phase = "resolving_location"
            self.event(
                f"Resolved search location: {city_name} ({center[0]:.4f}, {center[1]:.4f}), radius {self.criteria.radius_km:g} km, "
                f"minimum {self.criteria.min_employees} on-site employees",
                phase="resolving_location", city=city_key,
            )
            self.flush(force=True)
            providers = self.m.provider_factory(self.cfg)
            all_keys = list(self.cfg.providers.keys())
            for key in all_keys:
                st = self.cfg.providers[key]
                if key not in self.provider_state:
                    if st.enabled and (key in providers or key == "website"):
                        self.provider_state[key] = {"label": st.label, "status": "pending"}
                    elif not st.enabled:
                        self.provider_state[key] = {"label": st.label, "status": "disabled", "reason": st.disabled_reason}
            self._run_sources(providers, center, city_name, city_key, campaign_id, country)
            if not self.target_reached or not self.criteria.stop_at_target:
                self._run_website_stage(campaign_id, country)
        except DiscoveryInterrupted:
            status = "cancelled"
            self.phase = "cancelled"
            self.event("Search cancelled. Companies saved so far were kept.", level="warning", phase="cancelled")
        # Final status and summary --------------------------------------------------------
        failed = [k for k, v in self.provider_state.items() if v.get("status") == "failed"]
        partial = [k for k, v in self.provider_state.items() if v.get("status") == "partial"]
        succeeded = [k for k, v in self.provider_state.items() if v.get("status") == "succeeded"]
        if status != "cancelled":
            if failed and not (succeeded or partial):
                status = "failed"
                error_summary = "All discovery sources failed: " + "; ".join(
                    f"{k}: {self.provider_state[k].get('error', 'error')}" for k in failed)
            elif failed or partial:
                status = "completed_with_errors"
                bits = [f"{k} failed: {self.provider_state[k].get('error', 'error')}" for k in failed]
                bits += [f"{k} partial: {self.provider_state[k].get('error', 'some queries did not complete')}" for k in partial]
                error_summary = "Incomplete sources: " + "; ".join(bits)
        for st in self.provider_state.values():
            if status == "cancelled" and st.get("status") in {"pending", "running"}:
                st["status"] = "cancelled"  # never leave a finished run showing sources as pending
        self.recompute()
        enabled_sources = [k for k, v in self.provider_state.items() if v.get("status") not in {"disabled"}]
        exhausted = (
            bool(enabled_sources)
            and all(self.provider_state[k].get("status") == "succeeded" for k in enabled_sources)
            and not self.counters["deferred"]
            and status != "cancelled"
        )
        if status != "cancelled":
            self.phase = "completed"
            self.event(
                f"Discovery finished: {self.counters['inserted']} new and {self.counters['updated']} updated companies"
                f"{', ' + str(self.counters['deferred']) + ' deferred' if self.counters['deferred'] else ''}; "
                + ("all enabled sources completed." if exhausted else "the search is incomplete (see source status)."),
                phase="completed", level={"completed": "info", "completed_with_errors": "warning"}.get(status, "error"),
                inserted=self.counters["inserted"], updated=self.counters["updated"], deferred=self.counters["deferred"],
            )
        self.flush(status=status, force=True, finished=True)
        with self.sf() as session:
            run = session.get(DiscoveryRun, self.run_id)
            run.sources_exhausted = exhausted
            run.error_summary = error_summary
            run.elapsed_seconds = round(self.elapsed(), 2)
            auto = session.get(AutomationRun, self.automation_id) if self.automation_id else None
            if auto is not None:
                auto.status = {
                    "completed": AutomationRunStatus.SUCCEEDED, "completed_with_errors": AutomationRunStatus.SUCCEEDED,
                    "failed": AutomationRunStatus.FAILED, "cancelled": AutomationRunStatus.SKIPPED,
                }.get(status, AutomationRunStatus.FAILED)
                auto.finished_at = utc_now()
                auto.items_processed = self.counters["raw"]
                auto.items_created = self.counters["inserted"]
                auto.items_updated = self.counters["updated"]
                auto.error_message = error_summary
            session.commit()
        if self.http is not None:
            self.http.close()

    # ----------------------------------------------------------------- sources
    def _run_sources(self, providers, center, city_name, city_key, campaign_id, country) -> None:
        self.phase = "querying_sources"
        names = [k for k in providers if (self.only is None or k in self.only)]
        self.event(f"Querying {len(names)} discovery source{'s' if len(names) != 1 else ''}: "
                   + ", ".join(providers[k].label for k in names), phase="querying_sources")
        city_norm = normalize_city(city_name)
        with self.sf() as session:
            deduper = Deduper(self.cfg)
            from sqlalchemy.orm import selectinload

            for company in session.scalars(
                select(Company).where(Company.campaign_id == campaign_id).options(selectinload(Company.locations))
            ):
                deduper.seed(company)
            # Companies of OTHER campaigns take part in matching so overlapping city campaigns do not
            # store one business twice. They are never modified by this run.
            for company in session.scalars(
                select(Company).where(Company.campaign_id != campaign_id, Company.is_simulated.is_(False))
                .options(selectinload(Company.locations))
            ):
                deduper.seed(company, foreign=True)
        for key in names:
            if self.target_reached and self.criteria.stop_at_target:
                self.provider_state[key] = {**self.provider_state.get(key, {}), "status": "skipped",
                                            "reason": "Target reached; search was set to stop at the target"}
                continue
            self.checkpoint()
            self._run_one_source(providers[key], center, city_name, city_norm, campaign_id, country, deduper)

    def _run_one_source(self, provider, center, city_name, city_norm, campaign_id, country, deduper: Deduper) -> None:
        key = provider.key
        settings = self.cfg.providers[key]
        state = self.provider_state.setdefault(key, {"label": provider.label})
        state.update({"status": "running", "label": provider.label, "started_at": utc_now().isoformat(), "error": None})
        self.current_provider = key
        self.phase = "querying_sources"
        self.flush(force=True)
        t0 = time.monotonic()
        ctx = ProviderContext(
            center_lat=center[0], center_lon=center[1], radius_km=self.criteria.radius_km, city_name=city_name,
            http=self.http, config=self.cfg, settings=settings, checkpoint=self.checkpoint,
            emit=lambda message, level="info", **data: self.event(message, level=level, provider=key, **data),
            criteria=self.criteria.as_dict(),
        )
        self.event(f"Querying {provider.label}", provider=key, phase="querying_sources")
        try:
            result = provider.discover(ctx)
        except DiscoveryInterrupted:
            state.update({"status": "cancelled"})
            raise
        except ProviderUnavailable as exc:
            self._fail_source(state, key, str(exc), t0)
            return
        except Exception as exc:  # error isolation: any provider bug stays inside this provider
            logger.exception("Provider %s failed", key)
            self._fail_source(state, key, f"{type(exc).__name__}: {exc}", t0)
            return
        stats = self.http.stats_for(key)
        raw_n = len(result.candidates)
        self.phase = "collecting_candidates"
        self._bump("raw", raw_n)
        state.update({"raw": raw_n, "requests": stats.requests, "cache_hits": stats.cache_hits,
                      "retries": stats.retries, "failed_requests": stats.failures, "notes": result.notes})
        self.event(f"Collected {raw_n} raw candidates from {provider.label}"
                   + (f" ({stats.cache_hits} cached response{'s' if stats.cache_hits != 1 else ''})" if stats.cache_hits else ""),
                   provider=key, phase="collecting_candidates", raw=raw_n)
        self.flush(force=True)
        self.checkpoint()

        # --- Stage: geographical boundary, relevance and exclusions -------------------------
        funnel = {k: 0 for k in FUNNEL_KEYS}
        funnel["raw"] = raw_n
        self.phase = "checking_boundaries"
        prepared: list[Prepared] = []
        for raw in result.candidates:
            item = prepare(raw, center=center, criteria=self.criteria, cfg=self.cfg, city_norm=city_norm)
            if isinstance(item, Dropped):
                funnel["out_of_radius" if item.reason == "outside_radius" else "dropped_invalid"] += 1
                continue
            if item.excluded:
                reason = item.exclusion_reason or "excluded"
                short = reason.split(" (")[0][:80]
                bucket = self.counters["exclusion_reasons"]
                bucket[short] = bucket.get(short, 0) + 1
                cat = item.exclusion_category or "other"
                cats = self.counters["exclusion_categories"]
                cats[cat] = cats.get(cat, 0) + 1
                if not item.persist_excluded:
                    funnel["discarded"] += 1
                    continue
                funnel["excluded_records"] += 1
            prepared.append(item)
        funnel["kept"] = len(prepared)
        state["funnel"] = dict(funnel)
        self.event(
            f"Checked geography and relevance: {len(prepared)} records kept, {funnel['out_of_radius']} outside the "
            f"{self.criteria.radius_km:g} km radius, {funnel['discarded']} discarded as non-company records "
            f"({funnel['excluded_records']} kept as excluded for review)",
            provider=key, phase="checking_boundaries", kept=len(prepared), outside=funnel["out_of_radius"], discarded=funnel["discarded"],
        )
        self.flush(force=True)
        self.checkpoint()

        # --- Stage: duplicate detection ---------------------------------------------------
        self.phase = "removing_duplicates"
        groups: list[Group] = []
        batch: dict[int, list[Prepared]] = {}
        reasons: dict[str, int] = {}
        for p in prepared:
            group, dup, why = deduper.add(p)
            if dup:
                reasons[why or "match"] = reasons.get(why or "match", 0) + 1
            if id(group) not in batch:
                batch[id(group)] = []
                groups.append(group)
            batch[id(group)].append(p)
        funnel["groups"] = len(groups)
        funnel["duplicates"] = len(prepared) - len(groups)  # records merged into another record of this batch
        state["funnel"] = dict(funnel)
        self.event(
            f"Merged {funnel['duplicates']} duplicate record{'s' if funnel['duplicates'] != 1 else ''}; "
            f"{len(groups)} distinct companies from this source",
            provider=key, phase="removing_duplicates", duplicates=funnel["duplicates"], distinct=len(groups), reasons=reasons,
        )
        self.flush(force=True)
        self.checkpoint()

        # --- Stage: persistence -----------------------------------------------------------
        self.phase = "saving_companies"
        groups.sort(key=lambda g: _group_priority(g, batch[id(g)]), reverse=True)
        new_here = merged_here = deferred = foreign_skipped = 0
        deferred_sample: list[str] = []
        done = 0
        inserted_now = 0
        session = self.sf()
        try:
            persister = Persister(session, campaign_id=campaign_id, run_id=self.run_id, cfg=self.cfg,
                                  criteria=self.criteria, country=country)
            for group in groups:
                members = batch[id(group)]
                if group.foreign:
                    foreign_skipped += 1
                    continue
                if (
                    group.company_id is None and settings.bulk and inserted_now >= self.criteria.max_saved
                    and all(not m.excluded for m in members)
                    and not any(m.raw.employees is not None for m in members)
                ):
                    deferred += 1
                    if len(deferred_sample) < 15:
                        deferred_sample.append(members[0].name)
                    continue
                company, created, locs, evid = persister.save_group(group, members)
                self._bump("locations_added", locs)
                self._bump("evidence_added", evid)
                if company.id not in self.ledger:
                    self.ledger[company.id] = "inserted" if created else "updated"
                    session.add(DiscoveryRunCompany(run_id=self.run_id, company_id=company.id, outcome=self.ledger[company.id]))
                if created:
                    new_here += 1
                    if company.discovery_status != "excluded":
                        inserted_now += 1  # excluded records never use up the save budget
                else:
                    merged_here += 1
                if company.discovery_status != "excluded":
                    self.active_ids.add(company.id)
                else:
                    self.active_ids.discard(company.id)
                done += 1
                if done % SAVE_BATCH == 0:
                    session.commit()
                    funnel["deferred"] = deferred
                    state["funnel"] = dict(funnel)
                    self.event(f"Saving company records: {done}/{len(groups)}", provider=key, phase="saving_companies",
                               done=done, total=len(groups))
                    self.flush(force=True)
                    self.checkpoint()
                    self._check_target()
            session.commit()
        except DiscoveryInterrupted:
            session.commit()  # keep everything saved so far
            funnel["deferred"] = deferred
            state.update({"status": "cancelled", "new_companies": new_here, "funnel": dict(funnel)})
            raise
        finally:
            session.close()
        funnel["deferred"] = deferred
        state["funnel"] = dict(funnel)
        is_partial = bool(getattr(result, "partial", False))
        state.update({"status": "partial" if is_partial else "succeeded", "new_companies": new_here, "updated_existing": merged_here,
                      "duration_s": round(time.monotonic() - t0, 1), "finished_at": utc_now().isoformat(),
                      "deferred": deferred, "deferred_sample": deferred_sample})
        if is_partial:
            state["error"] = "; ".join(n for n in result.notes if "skipped" in n or "failed" in n or "HTTP" in n)[:300] or "some queries did not complete"
        if deferred:
            self.event(f"Save limit of {self.criteria.max_saved} new bulk records reached: {deferred} lower-priority candidates from "
                       f"{provider.label} were deferred (not lost: use 'Continue deferred' to process them)",
                       level="warning", provider=key, phase="saving_companies", deferred=deferred, sample=deferred_sample)
        self.event(f"Saved {new_here} new and updated {merged_here} existing company records from {provider.label}",
                   provider=key, phase="saving_companies", new=new_here, updated=merged_here)
        self._check_target()
        self.flush(force=True)

    def _fail_source(self, state: dict, key: str, error: str, t0: float) -> None:
        stats = self.http.stats_for(key) if self.http else None
        state.update({
            "status": "failed", "error": error[:300], "duration_s": round(time.monotonic() - t0, 1),
            "requests": stats.requests if stats else 0, "failed_requests": stats.failures if stats else 0,
            "finished_at": utc_now().isoformat(),
        })
        self.event(f"{state.get('label', key)} unavailable: {error[:200]}. Continuing with the remaining sources.",
                   level="error", provider=key)
        self.flush(force=True)

    def _check_target(self) -> None:
        """The run's *discovery* target: enough active candidates found. This says nothing about ICP matches."""
        if not self.target_reached and len(self.active_ids) >= self.criteria.target:
            self.target_reached = True
            self.event(f"Discovery target reached: {len(self.active_ids)} active candidates (target {self.criteria.target}). "
                       "ICP and qualified-lead progress is tracked separately.", phase=self.phase, target=self.criteria.target)
            self.flush(force=True)

    # ----------------------------------------------------------------- websites
    def _run_website_stage(self, campaign_id: int, country: str) -> None:
        settings = self.cfg.providers.get("website")
        if not (self.m.website_enabled and settings and settings.enabled):
            return
        state = self.provider_state.setdefault("website", {"label": settings.label})
        if not self.criteria.check_websites:
            state.update({"status": "succeeded", "raw": 0, "notes": ["Not checked in this search: research reads the chosen companies' websites"]})
            self.flush(force=True)
            return
        if self.only is not None and "website" not in self.only and state.get("status") == "succeeded":
            return
        ids = sorted(self.ledger)
        if not ids:
            with self.sf() as session:
                ids = list(session.scalars(select(Company.id).where(Company.campaign_id == campaign_id)))
        verifier = WebsiteVerifier(self.sf, self.http, self.cfg)
        with self.sf() as session:
            snaps, sites_deferred = verifier.select(session, campaign_id, ids)
        self.current_provider = "website"
        self.phase = "verifying_websites"
        t0 = time.monotonic()
        state.update({"status": "running", "started_at": utc_now().isoformat(), "error": None})
        if not snaps:
            state.update({"status": "succeeded", "raw": 0, "notes": ["No unchecked official websites in this run"]})
            self.event("Official websites: nothing new to check", provider="website", phase="verifying_websites")
            self.flush(force=True)
            return
        self.event(f"Checking {len(snaps)} official company websites (homepage and imprint, robots.txt respected)",
                   provider="website", phase="verifying_websites", sites=len(snaps))
        self.flush(force=True)

        def progress(totals: dict) -> None:
            self.counters["websites_checked"] = totals["checked"]
            self.counters["websites_reachable"] = totals["reachable"]
            self.counters["imprints_read"] = totals["imprint"]
            self.counters["employee_counts_found"] = totals["employees"]
            if totals["checked"] % 20 == 0:
                self.event(f"Official websites checked: {totals['checked']}/{len(snaps)} "
                           f"({totals['reachable']} reachable)", provider="website", phase="verifying_websites")
            self.flush()

        try:
            totals = verifier.run(snaps, checkpoint=self.checkpoint, emit=self.event, progress=progress)
        except DiscoveryInterrupted:
            state["status"] = "cancelled"
            raise
        stats = self.http.stats_for("website")
        state.update({
            "status": "partial" if sites_deferred else "succeeded", "raw": len(snaps), "websites_deferred": sites_deferred, "requests": stats.requests, "failed_requests": stats.failures,
            "cache_hits": stats.cache_hits, "retries": stats.retries, "robots_blocked": stats.robots_blocked,
            "reachable": totals["reachable"], "duration_s": round(time.monotonic() - t0, 1),
            "finished_at": utc_now().isoformat(),
            "notes": [f"{totals['reachable']}/{totals['checked']} websites reachable, {totals['robots_blocked']} blocked by robots.txt, "
                      f"{totals['employees']} employee statements, {totals['address_confirmed']} imprint addresses confirmed"],
        })
        self.counters["websites_deferred"] = sites_deferred
        if sites_deferred:
            state["error"] = f"{sites_deferred} websites were not checked yet (per-run limit); continue to check them"
        self.event(
            f"Official websites done: {totals['reachable']}/{totals['checked']} reachable, "
            f"{totals['imprint']} imprints read, {totals['employees']} published employee counts found",
            provider="website", phase="verifying_websites",
        )
        # Re-evaluate marker/status after website evidence (e.g. identity confirmations).
        self.flush(force=True)


def _group_priority(group: Group, members: list[Prepared]) -> tuple:
    return (
        not all(m.excluded for m in members),
        max(m.classification.relevance for m in members),
        any(m.website for m in members),
        any(m.raw.employees is not None for m in members),
        len({m.raw.source for m in members}),
    )
