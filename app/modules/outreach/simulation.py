"""Invented companies for trying the drafts. They live in a database file of their own beside the live one, so they can never
appear in a company list, a ranking, a number of the overview or an export of real companies."""

from __future__ import annotations

import hashlib
import json
import threading
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config_loader import config_for_settings
from app.core.errors import ConfigurationError, UnavailableError
from app.db.base import utc_now
from app.db.bootstrap import seed_default_campaign
from app.db.migrations import run_migrations
from app.db.models import Company, HumanApproval
from app.db.models.enums import ApprovalStatus
from app.db.session import create_db_engine, create_session_factory
from app.modules.campaigns.service import get_default_campaign
from app.research.decisions import ENTITY
from app.settings import Settings

FILE = "outreach_simulation.yaml"
DATABASE = "outreach_simulation.db"
MARK = "Simulation"
BY = "simulation fixture"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SimulatedFact(_M):
    field: str
    value: str
    text: str
    quotation: str
    title: str | None = None
    persona: str | None = None


class SimulatedCompany(_M):
    name: str = Field(pattern=rf"\({MARK}\)$")
    website: str = Field(pattern=r"^https://[a-z0-9-]+\.example$")  # a domain that can never belong to anybody
    industry: str
    town: str = Field(min_length=2)  # as it is written in a German message
    facts: list[SimulatedFact]


class _File(_M):
    companies: list[SimulatedCompany]


@lru_cache(maxsize=4)
def _load(path: str) -> list[SimulatedCompany]:
    try:
        return _File.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8"))).companies
    except Exception as exc:  # missing file, pydantic ValidationError or broken YAML
        raise ConfigurationError(f"Invalid configuration in {FILE}: {exc}") from exc


def simulated_companies(settings: Settings) -> list[SimulatedCompany]:
    return _load(str(settings.resolved_config_dir / FILE))


class SimulationSpace:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._engine: Engine | None = None
        self._sessions: sessionmaker[Session] | None = None

    def sessions(self) -> sessionmaker[Session]:
        with self._lock:
            if self._sessions is None:
                live = self._settings.sqlite_path()
                if live is None:
                    raise UnavailableError("The simulation needs a database file beside it")
                self._engine = create_db_engine(f"sqlite:///{(live.parent / DATABASE).as_posix()}")
                run_migrations(self._engine)
                sessions = create_session_factory(self._engine)
                with sessions() as session:
                    seed_default_campaign(session, config_for_settings(self._settings))
                    self._fill(session)
                self._sessions = sessions
            return self._sessions

    def close(self) -> None:
        with self._lock:
            if self._engine is not None:
                self._engine.dispose()
            self._engine = self._sessions = None

    def _fill(self, session: Session) -> None:
        campaign = get_default_campaign(session)
        known = set(session.scalars(select(Company.name)))
        for item in simulated_companies(self._settings):
            if item.name in known:
                continue
            company = Company(
                campaign_id=campaign.id, name=item.name, legal_name=item.name, website=item.website, domain=item.website.removeprefix("https://"), industry=item.industry,
                city=campaign.city, country="Germany", dedupe_key=f"simulation:{item.website}", is_simulated=True)
            session.add(company)
            session.flush()
            for fact in item.facts:
                key = hashlib.sha256(json.dumps([item.name, fact.field, fact.value]).encode()).hexdigest()[:20]
                note = {"key": key, "label": None, "derived": False, "town": item.town, "url": f"{item.website}/simulation", "accepted": True, "date": "Simulation", **fact.model_dump()}
                session.add(HumanApproval(
                    entity_type=ENTITY, entity_id=company.id, status=ApprovalStatus.APPROVED, reviewed_by=BY, decided_at=utc_now(), review_note=json.dumps(note, ensure_ascii=False)))
        session.commit()
