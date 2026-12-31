"""Research for a whole city: search for companies first if asked, then take the next ones that were never researched.

The search is the one of the Discover page and writes to the live records as it does there. Choosing only reads them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_loader import AppConfig
from app.core.errors import UnavailableError
from app.db.models import Campaign
from app.db.models.discovery import DiscoveryRun
from app.discovery import service as discovery_service
from app.discovery.geo import CityResolver, ResolvedCity
from app.discovery.pipeline import Criteria
from app.discovery.runner import ACTIVE_STATUSES, DiscoveryManager

_STATUS_ORDER = {"icp_match": 0}

Chosen = tuple[int, str, str]  # id, name, website


@dataclass(frozen=True)
class Candidates:
    """The companies of a city that were never researched, best first."""

    city: ResolvedCity
    companies: tuple[Chosen, ...]


class CityResearch:
    def __init__(self, session_factory: sessionmaker[Session], config: AppConfig, discovery: DiscoveryManager) -> None:
        self._sessions, self._config, self._discovery = session_factory, config, discovery

    def cities(self) -> list[ResolvedCity]:
        with self._sessions() as session:
            return CityResolver(session, self._config).list_cities()

    def city(self, key: str) -> ResolvedCity:
        """Only a city that is configured or was added before. Raises CityNotFoundError for any other."""
        with self._sessions() as session:
            return CityResolver(session, self._config).get(key, allow_lookup=False)

    def candidates(self, key: str, researched: Iterable[int]) -> Candidates:
        known = set(researched)
        with self._sessions() as session:
            city = CityResolver(session, self._config).get(key, allow_lookup=False)
            campaign = _campaign(session, city)
            rows = [] if campaign is None else discovery_service.load_company_rows(session, self._config, campaign.id, include_manual=True)
        # A second entry with the website of a researched company would only repeat its pages.
        seen = {r["domain"] for r in rows if r["id"] in known and r["domain"]}
        out: list[Chosen] = []
        for row in sorted(rows, key=_order):
            if row["id"] in known or row["is_simulated"] or row["status"] == "excluded" or row["domain"] in seen:
                continue
            if row["domain"]:
                seen.add(row["domain"])
            out.append((row["id"], row["name"], (row["website"] or "").strip()))
        return Candidates(city, tuple(out))

    # ------------------------------------------------------------------- the search
    def search(self, key: str) -> tuple[int, bool]:
        """The number of the search for this city, and whether it was started here. One that is already active is used."""
        cfg = self._discovery.cfg
        with self._sessions() as session:
            city = CityResolver(session, self._config).get(key, allow_lookup=False)
            campaign = _campaign(session, city)
            last = None if campaign is None else discovery_service.latest_run(session, campaign.id)
            if campaign is not None:
                active = session.scalar(select(DiscoveryRun.id).where(DiscoveryRun.campaign_id == campaign.id, DiscoveryRun.status.in_(ACTIVE_STATUSES)))
                if active is not None:
                    return active, False
            criteria = Criteria.from_dict(last.criteria if last else {"radius_km": city.default_radius_km}, cfg)
            verified_backup(session)
            campaign = discovery_service.ensure_campaign_for_city(session, self._config, cfg, city, criteria)
            run_id = discovery_service.create_run(session, campaign, city, criteria).id
            session.commit()
        self._discovery.start(run_id)
        return run_id, True

    def search_state(self, run_id: int | None) -> tuple[str, str | None]:
        """State and error of a search. One that is gone counts as interrupted."""
        with self._sessions() as session:
            run = session.get(DiscoveryRun, run_id) if run_id is not None else None
            return (run.status, run.error_summary) if run is not None else ("interrupted", None)

    def stop_search(self, run_id: int) -> None:
        self._discovery.cancel(run_id)


def is_active(state: str) -> bool:
    return state in ACTIVE_STATUSES


def verified_backup(session: Session) -> Path:
    """Use SQLite's online backup so committed WAL pages are included before discovery writes."""
    database = session.get_bind().url.database
    if not database or database == ":memory:":
        raise UnavailableError("City search requires a file database for its verified backup", code="backup_failed")
    source = Path(database).resolve()
    folder = source.parent / "backups"
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    backup = folder / f"city-search-{name}-{uuid.uuid4().hex}.db"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
            with closing(sqlite3.connect(backup)) as target:
                live.backup(target)
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            if not check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='companies'").fetchone():
                raise ValueError("Backup has no companies table")
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise UnavailableError(f"City search did not start: backup could not be verified ({exc})", code="backup_failed") from exc
    return backup


def _campaign(session: Session, city: ResolvedCity) -> Campaign | None:
    return session.scalar(select(Campaign).where(Campaign.city == city.key).order_by(Campaign.is_default.desc(), Campaign.id))


def _order(row: dict) -> tuple[object, ...]:
    distance = row["distance_km"]
    return (
        _STATUS_ORDER.get(row["status"], 1), not row["website"], distance is None or row["distance_approx"],
        distance if distance is not None else 0.0, row["name"].lower(), row["id"])
