"""Typed access to config/research_scoring.yaml, together with the group weights and levels of config/scoring.yaml."""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config_loader import ScoringConfig, config_for_settings
from app.core.errors import ConfigurationError
from app.research.personas import PERSONAS
from app.settings import Settings, get_settings

SCORING_RULES_FILE = "research_scoring.yaml"

ICP_MATCH, ESTIMATED_FIT, NEEDS_RESEARCH, EXCLUDED, QUALIFIED_LEAD = "icp_match", "estimated_fit", "needs_research", "excluded", "qualified_lead"
STATES = (ICP_MATCH, ESTIMATED_FIT, NEEDS_RESEARCH, EXCLUDED, QUALIFIED_LEAD)
RANKABLE = frozenset({ICP_MATCH, ESTIMATED_FIT})  # no configuration can put an undecided or excluded company into the Top 10

ATTRACTIVENESS, CANTEEN, BENEFITS, ON_SITE, SIGNALS, PEOPLE, EVIDENCE = "attractiveness", "canteen", "benefits", "on_site", "signals", "people", "evidence"
COMPONENTS = (ATTRACTIVENESS, ON_SITE, CANTEEN, BENEFITS, PEOPLE, SIGNALS, EVIDENCE)  # in the order they are shown

SIGNAL_TYPES = frozenset({"new_site", "relocation", "expansion", "return_to_office", "headcount_growth", "funding", "workplace_change", "benefits_initiative"})
MEAL_KINDS = frozenset({"dissatisfaction", "canteen", "external_provider", "shared_meals", "no_canteen"})
ON_SITE_WORK = frozenset({"production", "laboratory", "warehouse", "shifts", "office_first"})

Share = Annotated[float, Field(ge=0, le=1)]


def exact(value: float) -> Fraction:
    """0.1 as it is written, not as the computer stores it."""
    return Fraction(str(value))


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class State(_M):
    label: str
    meaning: str
    ranked: bool = False


class Component(_M):
    label: str
    group: Literal["icp_fit", "company_size", "buying_signals", "persona_access", "evidence_quality"]
    part: float = Field(gt=0)


class IndustryShares(_M):
    high: Share
    medium: Share


class AttractivenessRules(_M):
    industry: IndustryShares
    work_type: Share
    on_site_work: tuple[str, ...]

    @model_validator(mode="after")
    def _fits(self) -> AttractivenessRules:
        if exact(max(self.industry.high, self.industry.medium)) + exact(self.work_type) > 1:
            raise ValueError("industry and work type together must not exceed 1")
        if unknown := set(self.on_site_work) - ON_SITE_WORK:
            raise ValueError(f"unknown kind of work: {', '.join(sorted(unknown))}")
        return self


class Step(_M):
    start: int = Field(ge=0, alias="from")
    share: Share


class MealShare(_M):
    kind: str
    share: Share


class BenefitRules(_M):
    meal_subsidy: Share
    per_category: Share
    most: Share


class PeopleRules(_M):
    personas: dict[str, Share]
    director_from_imprint_only: Share
    other_manager: Share

    @model_validator(mode="after")
    def _every_persona(self) -> PeopleRules:
        if set(self.personas) != set(PERSONAS):
            raise ValueError(f"people.personas must name exactly: {', '.join(PERSONAS)}")
        return self


class SignalRules(_M):
    shares: dict[str, Share]
    vacancies: Share
    same_event_days: int = Field(ge=0)
    whole_company: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _every_type(self) -> SignalRules:
        if set(self.shares) != SIGNAL_TYPES:
            raise ValueError(f"signals.shares must name exactly: {', '.join(sorted(SIGNAL_TYPES))}")
        if unknown := set(self.whole_company) - SIGNAL_TYPES:
            raise ValueError(f"unknown signal: {', '.join(sorted(unknown))}")
        return self


class EvidenceRules(_M):
    source: dict[Literal["manual", "official", "register", "press", "directory"], Share]
    freshness: dict[Literal["current", "upcoming", "undated_live", "ageing", "undated"], Share]
    estimate: Share

    @model_validator(mode="after")
    def _complete(self) -> EvidenceRules:
        if len(self.source) != 5 or len(self.freshness) != 5:
            raise ValueError("evidence needs a value for every source quality and every freshness")
        return self


class ExplanationRules(_M):
    reasons: int = Field(ge=1, le=7)
    unknown_from_points: float = Field(ge=0)


class RankingRules(_M):
    top: int = Field(ge=1, le=100)
    next: int = Field(ge=0, le=500)


class RuleFile(_M):
    version: str = Field(min_length=1)
    states: dict[str, State]
    components: dict[str, Component]
    attractiveness: AttractivenessRules
    on_site: tuple[Step, ...]
    canteen: tuple[MealShare, ...]
    benefits: BenefitRules
    people: PeopleRules
    signals: SignalRules
    evidence: EvidenceRules
    explanation: ExplanationRules
    ranking: RankingRules

    @model_validator(mode="after")
    def _consistent(self) -> RuleFile:
        if set(self.states) != set(STATES):
            raise ValueError(f"states must be exactly: {', '.join(STATES)}")
        if {k for k, s in self.states.items() if s.ranked} - RANKABLE:
            raise ValueError("only icp_match and estimated_fit may be ranked")
        if set(self.components) != set(COMPONENTS):
            raise ValueError(f"components must be exactly: {', '.join(COMPONENTS)}")
        if [k for k, c in self.components.items() if c.group == "evidence_quality"] != [EVIDENCE]:
            raise ValueError("the group evidence_quality belongs to the component evidence alone")
        starts = [s.start for s in self.on_site]
        if not starts or starts[0] != 0 or starts != sorted(set(starts)) or [s.share for s in self.on_site] != sorted(s.share for s in self.on_site):
            raise ValueError("on_site must start at 0, and numbers and shares must rise")
        if len(self.canteen) != len(MEAL_KINDS) or {m.kind for m in self.canteen} != MEAL_KINDS:
            raise ValueError(f"canteen must list each of these once: {', '.join(sorted(MEAL_KINDS))}")
        return self


class ScoringRules:
    """The rules of one version. All points are exact fractions, so that no rounding depends on the order of a sum."""

    def __init__(self, file: RuleFile, base: ScoringConfig) -> None:
        self.file, self.base = file, base
        groups = {c.group for c in file.components.values()}
        weights = base.weights.model_dump()
        if missing := [g for g, w in weights.items() if w and g not in groups]:
            raise ConfigurationError(f"{SCORING_RULES_FILE}: no component uses the weight of {', '.join(missing)}")
        self.points: dict[str, Fraction] = {
            key: exact(weights[c.group]) * exact(c.part) / sum(exact(o.part) for o in file.components.values() if o.group == c.group)
            for key, c in file.components.items()}

    @property
    def version(self) -> str:
        """Both files take part in a score, so both versions name it."""
        return f"{self.file.version}+{self.base.version}"

    @cached_property
    def config_hash(self) -> str:
        content = {"rules": self.file.model_dump(mode="json", by_alias=True), "base": self.base.model_dump(mode="json")}
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]

    @cached_property
    def evidence_factor(self) -> Fraction:
        """Evidence points per point earned elsewhere, for a fact of the best quality."""
        others = 100 - self.points[EVIDENCE]
        return self.points[EVIDENCE] / others if others else Fraction(0)

    def size_share(self, people: int) -> Fraction:
        return exact([s for s in self.file.on_site if s.start <= people][-1].share)

    def ranked(self, state: str) -> bool:
        return state in RANKABLE and self.file.states[state].ranked


@lru_cache(maxsize=8)
def _load(path: str) -> RuleFile:
    file = Path(path)
    if not file.is_file():
        raise ConfigurationError(f"Configuration file not found: {file}")
    try:
        return RuleFile.model_validate(yaml.safe_load(file.read_text(encoding="utf-8")))
    except Exception as exc:  # pydantic ValidationError or broken YAML
        raise ConfigurationError(f"Invalid configuration in {file.name}: {exc}") from exc


def load_scoring_rules(settings: Settings | None = None) -> ScoringRules:
    settings = settings or get_settings()
    return ScoringRules(_load(str(settings.resolved_config_dir / SCORING_RULES_FILE)), config_for_settings(settings).scoring)
