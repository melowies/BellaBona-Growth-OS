"""config/economics.yaml: the assumptions of the forecast with reason, source and date, and the texts of the plan."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from string import Formatter
from typing import Literal

from pydantic import Field, model_validator

from app.core.config_loader import ConfigModel, _load_model
from app.core.errors import ConfigurationError
from app.settings import Settings

ECONOMICS_FILE = "economics.yaml"
Kind = Literal["benchmark", "price", "measured", "own"]
KIND_LABELS: dict[str, str] = {"benchmark": "Benchmark", "price": "List price", "measured": "Measured here", "own": "Own assumption"}
BUILD_KEYS = ("lead_engine", "outreach", "creative", "inbound")

# What the calculation reads. A value that is missing or misspelt in the file stops the page, not the arithmetic.
INPUT_KEYS = frozenset({
    "companies_found", "contactable_share", "letter_reply_rate", "call_share", "call_success_rate", "outbound_qualified_rate",
    "linkedin_budget", "linkedin_cpl", "linkedin_qualified_rate", "meta_budget", "meta_cpl", "meta_qualified_rate",
    "postage", "letter_production", "calls_per_company", "call_minutes", "phone_minute_price", "phone_number_price", "hosting_price",
    "electricity_price", "tasting_share", "tasting_portions", "meal_price", "reserve_share",
    "minutes_per_contact", "fixed_hours", "hourly_cost",
})

DOUBLE_COST_WORDS = frozenset({"linkedin_limit", "meta_limit", "shift_cost", "double_cost", "outbound_cost", "total", "double_leads", "double_total"})


class Source(ConfigModel):
    label: str = Field(min_length=1)
    url: str | None = Field(default=None, pattern=r"^https://")
    ref: str | None = None
    date: date

    @model_validator(mode="after")
    def _has_place(self) -> Source:
        if bool(self.url) == bool(self.ref):
            raise ValueError("A source needs either a url or a ref to a project file")
        return self


class Assumption(ConfigModel):
    key: str
    group: str
    label: str
    unit: str
    value: float
    min: float
    max: float
    step: float = Field(gt=0)
    kind: Kind
    reason: str = Field(min_length=1)
    source: Source | None = None

    @model_validator(mode="after")
    def _is_supported(self) -> Assumption:
        if not self.min <= self.value <= self.max:
            raise ValueError(f"{self.key}: {self.value} is not between {self.min} and {self.max}")
        if self.key.endswith("_cpl") and self.min <= 0:
            raise ValueError(f"{self.key}: a cost per lead must be above zero")
        if self.kind != "own" and self.source is None:
            raise ValueError(f"{self.key}: only an own assumption may have no source")
        return self


class Running(ConfigModel):
    computer_kw: float = Field(ge=0)
    research_hours_per_company: float = Field(ge=0)
    creative_hours: float = Field(ge=0)


class Build(ConfigModel):
    label: str
    covers: str


class DoubleCost(ConfigModel):
    trigger: str
    actions: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _has_known_words(self) -> DoubleCost:
        used = {name for text in (self.trigger, *self.actions) for _, name, _, _ in Formatter().parse(text) if name is not None}
        if used - DOUBLE_COST_WORDS:
            raise ValueError(f"unknown words in braces: {sorted(used - DOUBLE_COST_WORDS)}")
        return self


class Week(ConfigModel):
    week: int
    title: str
    items: str


class Experiment(ConfigModel):
    title: str
    hypothesis: str
    measure: str
    stop: str


class ComplianceRule(ConfigModel):
    channel: str
    rule: str
    handling: str
    law: list[str] = Field(min_length=1)


class EconomicsConfig(ConfigModel):
    version: str
    horizon_days: int = Field(gt=0)
    inputs: list[Assumption]
    running: Running
    builds: dict[str, Build]
    double_cost: DoubleCost
    plan: list[Week]
    experiments: list[Experiment] = Field(min_length=3, max_length=3)
    experiments_note: str
    compliance: list[ComplianceRule] = Field(min_length=1)
    compliance_note: str
    laws: dict[str, Source]

    @model_validator(mode="after")
    def _is_complete(self) -> EconomicsConfig:
        keys = [i.key for i in self.inputs]
        if len(set(keys)) != len(keys) or set(keys) != INPUT_KEYS:
            wrong = sorted(set(keys) ^ INPUT_KEYS) or "one key twice"
            raise ValueError(f"inputs must name every value of the calculation once: {wrong}")
        if set(self.builds) != set(BUILD_KEYS):
            raise ValueError(f"builds must be {', '.join(BUILD_KEYS)}")
        if [w.week for w in self.plan] != [1, 2, 3, 4]:
            raise ValueError("plan must name weeks 1 to 4 in order")
        unknown = {law for rule in self.compliance for law in rule.law} - set(self.laws)
        if unknown:
            raise ValueError(f"unknown laws: {', '.join(sorted(unknown))}")
        return self

    def values(self) -> dict[str, float]:
        return {i.key: i.value for i in self.inputs}

    def groups(self) -> dict[str, list[Assumption]]:
        grouped: dict[str, list[Assumption]] = {}
        for item in self.inputs:
            grouped.setdefault(item.group, []).append(item)
        return grouped


@lru_cache(maxsize=8)
def _load(path: str, _changed: int) -> EconomicsConfig:
    return _load_model(Path(path), EconomicsConfig)


def load_economics(settings: Settings) -> EconomicsConfig:
    """Read again after the file changed, so an edit shows after a reload."""
    path = settings.resolved_config_dir / ECONOMICS_FILE
    try:
        return _load(str(path), path.stat().st_mtime_ns)
    except OSError as exc:
        raise ConfigurationError(f"Could not read {path.name}: {exc}") from exc


def read_values(config: EconomicsConfig, given: dict[str, str]) -> tuple[dict[str, float], dict[str, str]]:
    """The values to calculate with, and a message for every entry that cannot be used. Such an entry keeps the planned value."""
    values, problems = config.values(), {}
    for item in config.inputs:
        text = given.get(item.key)
        if text is None:
            continue
        try:
            number = float(text.strip().replace(",", "."))
        except ValueError:
            number = float("nan")
        if item.min <= number <= item.max:
            values[item.key] = number
        else:
            problems[item.key] = (
                f"{item.group}, {item.label}: enter a number from {item.min:g} to {item.max:,.0f}. "
                f"Until then the planned value {item.value:g} is used."
            )
    return values, problems
