"""Scores of researched companies: read from the live records, calculated from the stored findings, kept in the research
database. The live records are never written: `lead_scores` and the pipeline stages stay as they are.

`Scorer` also calculates again on a later day or after a change of the rules. That needs no page, network or model.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date

from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConfigurationError
from app.core.logging import get_logger
from app.db.base import utc_now
from app.db.models import Company, CompanyLocation
from app.discovery import icp
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import distance_from_center, is_reliable_coordinate
from app.research.config import Intelligence
from app.research.facts import Fact
from app.research.imprint_identity import confirmed_by_imprint
from app.research.jobs import PermanentFailure, StageContext
from app.research.prospects import CONFIRMED, NEGATIVE, OPEN, Known, LiveSite, Profile
from app.research.queue import StageOutcome
from app.research.resolve_stage import ReadLive, resolve_company, save_facts
from app.research.scoring import Score, calculate
from app.research.scoring_config import ScoringRules
from app.research.sources.base import OK
from app.research.store import ResearchStore

logger = get_logger("app.research.score_stage")
ReadProfile = Callable[[int], Profile | None]

_REASONS = {
    icp.REASON_INDUSTRY_NOT_TARGETED: "The industry is outside the target group", icp.REASON_INDUSTRY_UNKNOWN: "The industry is unknown",
    icp.REASON_INDUSTRY_UNCONFIRMED: "The industry may be outside the target group", icp.REASON_INDUSTRY_WEAK: "The industry rests on weak evidence",
    icp.REASON_INDUSTRY_CONFLICT: "The evidence for the industry conflicts", icp.REASON_OUTSIDE_RADIUS: "All known sites are outside the search radius",
    icp.REASON_LOCATION_UNVERIFIED: "The position of the site is not known", icp.REASON_SITE_ADDRESS_UNVERIFIED: "The address of the site is not confirmed",
    icp.REASON_IDENTITY_UNCONFIRMED: "Only one source knows the company, so its identity is not confirmed",
}
# Live exclusions that follow from the criteria, which are judged here again.
_JUDGED_AGAIN = frozenset({"below_minimum", "industry_not_selected"})


# ------------------------------------------------------------------ the live records
def profile_reader(session_factory: sessionmaker[Session], discovery: DiscoveryConfig) -> ReadProfile:
    def read(company_id: int) -> Profile | None:
        with session_factory() as session:
            company = session.get(Company, company_id)
            return None if company is None else _profile(session, company, discovery)
    return read


def _profile(session: Session, company: Company, discovery: DiscoveryConfig) -> Profile:
    criteria = icp.criteria_lookup(session, discovery)(company)
    result = icp.evaluate_stored(session, company, criteria)
    blocked, notes = [], []
    if company.is_simulated:
        blocked.append("This is a simulated company")
    if company.discovery_status == "excluded" and company.exclusion_category not in _JUDGED_AGAIN:
        blocked.append(f"The company list excludes this entry: {company.exclusion_reason or company.exclusion_category or 'no reason given'}")
    elif company.discovery_status == "excluded":
        notes.append(f"The company list excludes this entry: {company.exclusion_reason or company.exclusion_category}")
    return Profile(
        name=company.name, city=criteria.city, country=company.campaign.country, minimum=criteria.discovery_minimum,
        sites=tuple(sorted({_site(p, criteria) for p in company.locations if p.city is not None}, key=lambda s: (s.town, s.postcode or "", s.street or "", str(s.inside), s.verified))),
        industry=_known(result, icp.INDUSTRY), location=_known(result, icp.LOCATION), identity=_known(result, icp.IDENTITY),
        personas=frozenset(company.campaign.persona_keys or ()), blocked=tuple(blocked), notes=tuple(notes))


def _known(result: icp.IcpEvaluation, criterion: str) -> Known:
    for state, reasons in ((NEGATIVE, result.negative.get(criterion)), (OPEN, result.incomplete.get(criterion))):
        if reasons:
            return Known(state, "; ".join(_REASONS.get(r, r.replace("_", " ")) for r in reasons))
    return Known(CONFIRMED, f"{icp.CRITERION_LABELS[criterion]} confirmed in the company record")


def _site(place: CompanyLocation, criteria: icp.IcpCriteria) -> LiveSite:
    """With the same tests of the position as the live evaluation."""
    confidence = icp.site_confidence(place)
    usable = is_reliable_coordinate(place.latitude, place.longitude) and place.coordinate_quality != "place" and confidence not in ("approximate", "none")
    distance = None
    if usable:
        distance = distance_from_center(place.latitude, place.longitude, *criteria.center) if criteria.center else place.distance_km
    return LiveSite(place.city, place.postal_code, place.street, None if distance is None else distance <= criteria.radius_km, confidence in icp.VERIFIED_LOCATION)


# ------------------------------------------------------------------ calculating and storing
@dataclass(frozen=True)
class Scored:
    facts: Sequence[Fact]
    facts_hash: str
    score: Score


def _hash(facts: Sequence[Fact], profile: Profile) -> str:
    def without_visits(value: object) -> object:
        if isinstance(value, dict):
            return {k: without_visits(v) for k, v in value.items() if k != "seen_on"}
        return [without_visits(v) for v in value] if isinstance(value, (list, tuple)) else value
    content = [[f.field, f.value, f.state, f.confidence, without_visits(dict(f.details))] for f in facts]
    return hashlib.sha256(json.dumps([content, asdict(profile)], sort_keys=True, default=sorted, ensure_ascii=False).encode()).hexdigest()


class Scorer:
    def __init__(
        self, store: ResearchStore, live: ReadLive, profile: ReadProfile, config: Intelligence, rules: ScoringRules, *, today: Callable[[], date] = lambda: utc_now().date(),
    ) -> None:
        self.store, self.rules, self.today = store, rules, today
        self._live, self._profile, self._config = live, profile, config

    def check_version(self) -> None:
        """Scores of one version must be comparable, so changed rules need a new version."""
        if self.store.query("SELECT 1 FROM scores WHERE rules_version = ? AND config_hash != ? LIMIT 1", (self.rules.version, self.rules.config_hash)):
            raise ConfigurationError(
                f"The scoring rules have changed, but their version is still {self.rules.version}. Raise `version` in config/research_scoring.yaml or config/scoring.yaml")

    def facts(self, company_id: int) -> list[Fact] | None:
        """The facts for today without a score, which works with any rules. None if the company no longer exists."""
        live = self._live(company_id)
        return None if live is None else resolve_company(self.store, live, company_id, self.today(), self._config)

    def profile(self, company_id: int) -> Profile | None:
        return self._profile(company_id)

    def is_researched(self, company_id: int) -> bool:
        """Whether its pages were read for facts, whatever came of it."""
        return bool(self.store.query(f"SELECT 1 FROM ({_RESEARCHED}) WHERE company_id = ?", (company_id,)))

    def update(self, company_id: int) -> Sequence[Fact] | None:
        """Bring one company to today and to its live record as it is now, and return its facts. None if there are none to have."""
        self.check_version()
        today = self.today()
        with self.store.transaction() as db:
            scored = self.calculate(company_id, today) if self.is_researched(company_id) else None
            if scored is None:
                return None
            holds = db.execute("SELECT s.facts_hash, d.as_of, d.rules_version FROM score_days d JOIN scores s ON s.id = d.score_id WHERE d.company_id = ?", (company_id,)).fetchone()
            if holds is None or tuple(holds) != (scored.facts_hash, today.isoformat(), self.rules.version):
                self.save(db, company_id, scored, today)
        return scored.facts

    def calculate(self, company_id: int, today: date) -> Scored | None:
        """None if the company no longer exists."""
        live, profile = self._live(company_id), self._profile(company_id)
        if live is None or profile is None:
            return None
        pages = self.store.query(
            "SELECT count(DISTINCT url) AS n FROM documents WHERE company_id = ? AND status = ? AND source != 'gleif'", (company_id, OK))[0]["n"]
        profile = replace(profile, pages_read=pages)
        if profile.identity.state == OPEN and (url := confirmed_by_imprint(self.store, company_id, profile.name, profile.sites)):
            profile = replace(profile, identity=Known(CONFIRMED, f"Identity confirmed by the company's own legal notice at a known address: {url}"))
        # Both read the same minimum, but not in one step.
        facts = resolve_company(self.store, replace(live, minimum=profile.minimum), company_id, today, self._config)
        return Scored(facts, _hash(facts, profile), calculate(facts, profile, self.rules))

    def save(self, db: sqlite3.Connection, company_id: int, scored: Scored, today: date) -> bool:
        """True if the result differs from the last one and became a new row. The facts are those of the same day."""
        save_facts(db, company_id, scored.facts, today)
        s = scored.score
        content = {
            "rules_version": self.rules.version, "config_hash": self.rules.config_hash, "eligibility": s.state, "total": s.total, "possible": s.possible,
            "components": _json({"rows": s.components, "criteria": s.criteria, "level": s.level}), "missing": _json(s.missing), "notes": _json(s.notes), "explanation": _json(s.explanation)}
        last = db.execute("SELECT * FROM scores WHERE company_id = ? ORDER BY id DESC LIMIT 1", (company_id,)).fetchone()
        new = last is None or any(last[k] != v for k, v in content.items())
        number = last["id"] if last is not None else None
        if new:
            row = {"company_id": company_id, "facts_hash": scored.facts_hash, "as_of": today.isoformat(), **content}
            number = db.execute(f"INSERT INTO scores ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values())).lastrowid
        db.execute("INSERT OR REPLACE INTO score_days VALUES (?, ?, ?, ?)", (company_id, number, self.rules.version, today.isoformat()))
        return new

    def refresh(self, *, everything: bool = False) -> int:
        """Bring the scores of all researched companies to today and to the current rules. Returns how many were calculated."""
        self.check_version()
        today = self.today()
        rows = self.store.query(
            f"SELECT r.company_id, d.as_of, d.rules_version FROM ({_RESEARCHED}) r LEFT JOIN score_days d USING (company_id) ORDER BY r.company_id")
        done = 0
        for row in rows:
            if not everything and (row["as_of"], row["rules_version"]) == (today.isoformat(), self.rules.version):
                continue
            company_id = row["company_id"]
            with self.store.transaction() as db:  # also while calculating, so that a running job cannot save newer facts in between
                if not everything and db.execute("SELECT 1 FROM score_days WHERE company_id = ? AND as_of = ? AND rules_version = ?",
                                                 (company_id, today.isoformat(), self.rules.version)).fetchone():
                    continue  # another request brought it to today while this one waited
                scored = self.calculate(company_id, today)
                if scored is None:  # removed from the live records: its rows stay as history, but no list shows it
                    db.execute("DELETE FROM score_days WHERE company_id = ?", (company_id,))
                else:
                    self.save(db, company_id, scored, today)
                    done += 1
        return done

    def current(self, company_id: int) -> dict[str, object] | None:
        """The valid score of one company, or None if it was never researched."""
        rows = self.store.query(f"{_CURRENT} WHERE d.company_id = ?", (company_id,))
        return as_dict(rows[0]) if rows else None

    def all_current(self) -> list[dict[str, object]]:
        return [as_dict(row) for row in self.store.query(f"{_CURRENT} ORDER BY d.company_id")]


_RESEARCHED = ("SELECT company_id FROM job_stages WHERE stage = 'extract' AND completed > 0"
               " UNION SELECT company_id FROM findings UNION SELECT company_id FROM score_days")
_CURRENT = ("SELECT s.*, d.as_of AS calculated_for, n.name FROM score_days d JOIN scores s ON s.id = d.score_id"
            " LEFT JOIN research_companies n ON n.company_id = d.company_id")


def as_dict(row: sqlite3.Row) -> dict[str, object]:
    stored = json.loads(row["components"])
    return {
        "company_id": row["company_id"], "name": row["name"] or f"Company {row['company_id']}", "state": row["eligibility"], "total": row["total"], "possible": row["possible"],
        "level": stored["level"], "components": stored["rows"], "criteria": stored["criteria"], "missing": json.loads(row["missing"]), "notes": json.loads(row["notes"]),
        "explanation": json.loads(row["explanation"]), "rules_version": row["rules_version"], "calculated_for": row["calculated_for"], "unchanged_since": row["as_of"]}


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


class ScoreStage:
    """The last stage of a job."""

    name, uses_model = "score", False

    def __init__(self, scorer: Scorer) -> None:
        self._scorer = scorer

    def run(self, context: StageContext) -> StageOutcome:
        try:
            self._scorer.check_version()
        except ConfigurationError as exc:
            raise PermanentFailure(str(exc)) from exc
        today = self._scorer.today()
        scored = self._scorer.calculate(context.company_id, today)
        if scored is None:
            raise PermanentFailure("The company no longer exists")
        s = scored.score
        return StageOutcome(
            {"state": s.state, "total": s.total, "possible": s.possible, "level": s.level},
            lambda db: self._scorer.save(db, context.company_id, scored, today))
