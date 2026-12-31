"""Typed access to config/calculator.yaml, and the values the page receives."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.config_loader import config_for_settings
from app.core.errors import ConfigurationError
from app.settings import Settings

FILE = "calculator.yaml"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Year(_M):
    meal_value_eur: float = Field(gt=0, lt=20)
    source: str
    url: str = Field(pattern=r"^https://")
    guideline: str
    guideline_url: str = Field(pattern=r"^https://")


class Start(_M):
    people: int = Field(ge=1, le=100_000)
    days_per_month: int = Field(ge=1, le=23)
    participation_percent: int = Field(ge=1, le=100)
    meal_price_eur: float
    subsidy_eur: float = Field(ge=0)


class CalculatorConfig(_M):
    checked_on: date
    years: dict[int, Year] = Field(min_length=1)
    subsidy_margin_eur: float = Field(ge=0)
    flat_tax_percent: float = Field(gt=0, lt=100)
    flat_tax_source: str
    flat_tax_url: str = Field(pattern=r"^https://")
    solidarity_percent: float = Field(ge=0, lt=100)
    solidarity_source: str
    solidarity_url: str = Field(pattern=r"^https://")
    start: Start

    @field_validator("years")
    @classmethod
    def _sorted(cls, value: dict[int, Year]) -> dict[int, Year]:
        return dict(sorted(value.items()))


@lru_cache(maxsize=4)
def _load(path: Path, changed: int) -> CalculatorConfig:
    try:
        return CalculatorConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise ConfigurationError(f"{path.name} is not valid: {exc}") from exc


def load_calculator_config(settings: Settings) -> CalculatorConfig:
    path = settings.resolved_config_dir / FILE
    try:
        return _load(path, path.stat().st_mtime_ns)
    except FileNotFoundError as exc:
        raise ConfigurationError(f"{path.name} is missing") from exc


def cents(value: float) -> int:
    return round(value * 100)


def page_values(settings: Settings) -> dict[str, Any]:
    """All numbers of the page. Money in cents, so that no rounding error of the browser can show."""
    cfg, offer = load_calculator_config(settings), config_for_settings(settings).offer
    low, high = cents(float(offer.meal_price_min_eur)), cents(float(offer.meal_price_max_eur))
    if not low <= cents(cfg.start.meal_price_eur) <= high:
        raise ConfigurationError(f"{FILE}: the first meal price lies outside the prices of offer.yaml")
    return {
        "years": {str(k): {"meal": cents(y.meal_value_eur), "source": y.source, "url": y.url, "guideline": y.guideline, "guideline_url": y.guideline_url}
                  for k, y in cfg.years.items()},
        "margin": cents(cfg.subsidy_margin_eur), "flat_percent": cfg.flat_tax_percent, "soli_percent": cfg.solidarity_percent,
        "price_min": low, "price_max": high,
        "start": {"people": cfg.start.people, "days": cfg.start.days_per_month, "participation": cfg.start.participation_percent,
                  "price": cents(cfg.start.meal_price_eur), "subsidy": cents(cfg.start.subsidy_eur)},
    }
