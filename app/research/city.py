"""Research for a whole city: search for companies first if asked, then take the next ones that were never researched.

The search is the one of the Discover page and writes to the live records as it does there. Choosing only reads them.
"""

from __future__ import annotations

from collections import Counter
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
from app.db.models.discovery import DiscoveryEvent, DiscoveryRun
from app.discovery import service as discovery_service
from app.discovery.config import DiscoveryConfig
from app.discovery.normalize import legal_form
from app.discovery.quick import fold
from app.discovery.geo import CityResolver, ResolvedCity
from app.discovery.pipeline import Criteria
from app.discovery.runner import ACTIVE_STATUSES, DiscoveryManager

_STATUS_ORDER = {"icp_match": 0}
KEPT_BACKUPS = 5
FIRST_SEARCH_RADIUS_KM = 8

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
        names = Counter(fold(r["name"]) for r in rows)
        order = lambda r: _order(r, _promise(r, self._discovery.cfg, repeated=names[fold(r["name"])] > 1))
        out: list[Chosen] = []
        for row in sorted(rows, key=order):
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
            # A town searched for the first time: a small circle is minutes faster and holds far more companies than one job reads.
            first = {"radius_km": min(city.default_radius_km, FIRST_SEARCH_RADIUS_KM), "check_websites": False}
            criteria = Criteria.from_dict(last.criteria if last else first, cfg)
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

    def search_progress(self, run_id: int | None) -> str | None:
        """The latest thing the search reported, so that waiting shows what happens."""
        with self._sessions() as session:
            events = [] if run_id is None else session.scalars(
                select(DiscoveryEvent.message).where(DiscoveryEvent.run_id == run_id).order_by(DiscoveryEvent.seq.desc()).limit(1)).all()
        return events[0] if events else None

    def stop_search(self, run_id: int) -> None:
        self._discovery.cancel(run_id)


def is_active(state: str) -> bool:
    return state in ACTIVE_STATUSES


def verified_backup(session: Session) -> Path:
    """A checked copy of the records before a search writes to them, without the stored web pages.

    The page cache is most of the file and can be fetched again; copying it took half a minute and a gigabyte per search.
    The copy is read in one transaction, so committed WAL pages are included. Only the newest KEPT_BACKUPS stay."""
    database = session.get_bind().url.database
    if not database or database == ":memory:":
        raise UnavailableError("City search requires a file database for its verified backup", code="backup_failed")
    source = Path(database).resolve()
    folder = source.parent / "backups"
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    backup = folder / f"city-search-{name}-{uuid.uuid4().hex}.db"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _copy_records(source, backup)
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite integrity check failed")
            if not check.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='companies'").fetchone():
                raise ValueError("Backup has no companies table")
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise UnavailableError(f"City search did not start: backup could not be verified ({exc})", code="backup_failed") from exc
    for old in sorted(folder.glob("city-search-*.db"), key=lambda f: f.name)[:-KEPT_BACKUPS]:
        old.unlink(missing_ok=True)
    return backup


def _copy_records(source: Path, backup: Path) -> None:
    """Every table, index and trigger of `source`; the rows of the page cache stay behind."""
    with closing(sqlite3.connect(backup.as_uri(), uri=True, isolation_level=None)) as target:
        target.execute("ATTACH DATABASE ? AS live", (source.as_uri() + "?mode=ro",))
        target.execute("BEGIN")
        schema = target.execute(
            "SELECT type, name, sql FROM live.sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'").fetchall()
        for kind, table, sql in schema:
            if kind != "table":
                continue
            target.execute(sql)
            if table != "http_cache":
                quoted = table.replace('"', '""')
                target.execute(f'INSERT INTO main."{quoted}" SELECT * FROM live."{quoted}"')
        if target.execute("SELECT 1 FROM live.sqlite_master WHERE name='sqlite_sequence'").fetchone() \
                and target.execute("SELECT 1 FROM main.sqlite_master WHERE name='sqlite_sequence'").fetchone():
            target.execute("DELETE FROM main.sqlite_sequence")
            target.execute("INSERT INTO main.sqlite_sequence SELECT * FROM live.sqlite_sequence")
        for kind, _name, sql in schema:
            if kind != "table":
                target.execute(sql)
        version = target.execute("PRAGMA live.user_version").fetchone()[0]
        target.execute("COMMIT")
        target.execute(f"PRAGMA main.user_version = {int(version)}")


def _campaign(session: Session, city: ResolvedCity) -> Campaign | None:
    return session.scalar(select(Campaign).where(Campaign.city == city.key).order_by(Campaign.is_default.desc(), Campaign.id))


def _promise(row: dict, cfg: DiscoveryConfig, *, repeated: bool) -> int:
    """How likely research is worth its minutes, from what the search already recorded. Higher is read first."""
    corporate = legal_form(row["legal_name"] or row["name"], set(cfg.corporate_forms)) is not None
    points = 0
    if (row["employees_onsite"] or row["employees_company_wide"] or 0) >= cfg.defaults.min_onsite_employees:
        points += 4
    if row["industry"] not in (None, "", "unknown", "retail", "hospitality"):
        points += 2
    if corporate:
        points += 2
    # A local agency or one of several branches has a few desks and no own decision about lunch.
    if repeated or (row["industry"] == "finance_insurance" and not corporate):
        points -= 4
    return points


def _order(row: dict, promise: int = 0) -> tuple[object, ...]:
    distance = row["distance_km"]
    return (
        _STATUS_ORDER.get(row["status"], 1), not row["website"], -promise, distance is None or row["distance_approx"],
        distance if distance is not None else 0.0, row["name"].lower(), row["id"])
