"""Typed access to config/discovery.yaml."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import ConfigurationError
from app.settings import Settings, get_settings

DISCOVERY_FILE = "discovery.yaml"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Defaults(_M):
    radius_km: int = 25
    min_onsite_employees: int = 50
    target_companies: int = 50
    language: str = "de"
    max_saved_per_run: int = 600


class HttpConfig(_M):
    user_agent: str
    timeout_seconds: float = 25
    max_retries: int = 3
    backoff_base_seconds: float = 1.5
    backoff_max_seconds: float = 30
    default_min_interval_seconds: float = 1.0
    cache_ttl_hours: float = 168


class ProviderSettings(_M):
    enabled: bool = False
    label: str
    kind: str = ""
    endpoints: list[str] = Field(default_factory=list)
    endpoint: str | None = None
    photon_url: str | None = None  # second map service, used only when every endpoint fails
    min_interval_seconds: float = 1.0
    per_host_min_interval_seconds: float = 1.5
    timeout_seconds: float = 25
    workers: int = 4
    max_sites_per_run: int = 300
    time_budget_seconds: float | None = None
    max_requests: int | None = None
    # Bulk sources return many low-signal records; the per-run save cap applies to them only.
    bulk: bool = False
    disabled_reason: str | None = None


class IndustryGroup(_M):
    key: str
    label: str
    industries: list[str]
    priority: bool = False


class ExclusionCategory(_M):
    key: str
    label: str
    reason: str
    corporate_override: bool = False
    # A commercial legal form in the name outranks this category ("Muster Stiftung & Co. KG" is a company).
    legal_form_override: bool = False
    osm: dict[str, list[str]] = Field(default_factory=dict)
    names: list[str] = Field(default_factory=list)
    # Terms in a website's own title or description that identify this kind of venue.
    site_terms: list[str] = Field(default_factory=list)


class PlaceNameRules(_M):
    """Names of places and buildings, applied only to register items that carry no company fact at all."""

    single_word: list[str] = Field(default_factory=list)
    anywhere: list[str] = Field(default_factory=list)


class NonEntityRules(_M):
    osm: dict[str, list[str]] = Field(default_factory=dict)
    names: list[str] = Field(default_factory=list)


class BuildingCompanyRules(_M):
    facility_tags: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)


class SingleVenueRules(_M):
    reservation: list[str] = Field(default_factory=list)
    venue: list[str] = Field(default_factory=list)
    not_with: list[str] = Field(default_factory=list)


class FoodRules(_M):
    """What tells food production, food technology, trade, suppliers and venues apart (see app/discovery/food.py)."""

    production_labels: list[str] = Field(default_factory=list)
    production_names: list[str] = Field(default_factory=list)
    production_with_food: list[str] = Field(default_factory=list)
    production_words: list[str] = Field(default_factory=list)
    trade_words: list[str] = Field(default_factory=list)
    technology_terms: list[str] = Field(default_factory=list)
    technology_process_terms: list[str] = Field(default_factory=list)
    supplier_terms: list[str] = Field(default_factory=list)
    venue_labels: list[str] = Field(default_factory=list)
    single_venue: SingleVenueRules = Field(default_factory=SingleVenueRules)


class DiscoveryConfig(_M):
    defaults: Defaults
    http: HttpConfig
    providers: dict[str, ProviderSettings]
    industry_groups: list[IndustryGroup]
    osm_office_industry: dict[str, str | None]
    osm_craft_industry: dict[str, str] = Field(default_factory=dict)
    osm_other_excluded_office: list[str] = Field(default_factory=list)
    non_entity: NonEntityRules = Field(default_factory=NonEntityRules)
    exclusion_categories: list[ExclusionCategory] = Field(default_factory=list)
    individual_hints: list[str] = Field(default_factory=list)
    place_names: PlaceNameRules = Field(default_factory=PlaceNameRules)
    building_company: BuildingCompanyRules = Field(default_factory=BuildingCompanyRules)
    food: FoodRules = Field(default_factory=FoodRules)
    osm_small_practice_office: list[str]
    osm_single_professional_office: list[str] = Field(default_factory=list)
    small_practice_hints: list[str] = Field(default_factory=list)
    osm_small_practice_keep_with_website: list[str] = Field(default_factory=list)
    excluded_domains: dict[str, str] = Field(default_factory=dict)
    industry_keywords: dict[str, list[str]] = Field(default_factory=dict)
    website_weak_keywords: list[str] = Field(default_factory=list)
    city_aliases: dict[str, str] = {}
    legal_suffixes: list[str]
    corporate_forms: list[str]
    non_company_domains: list[str]

    def category(self, key: str) -> ExclusionCategory | None:
        return next((c for c in self.exclusion_categories if c.key == key), None)

    def group(self, key: str) -> IndustryGroup | None:
        return next((g for g in self.industry_groups if g.key == key), None)

    def industries_for_groups(self, group_keys: list[str] | None) -> set[str]:
        if not group_keys:
            group_keys = [g.key for g in self.industry_groups if g.priority]
        out: set[str] = set()
        for key in group_keys:
            grp = self.group(key)
            if grp:
                out.update(grp.industries)
        return out

    def group_of_industry(self, industry: str) -> str | None:
        for grp in self.industry_groups:
            if industry in grp.industries:
                return grp.key
        return None


def _load(path: Path) -> DiscoveryConfig:
    if not path.is_file():
        raise ConfigurationError(f"Configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data: Any = yaml.safe_load(handle)
    try:
        config = DiscoveryConfig.model_validate(data)
    except Exception as exc:  # pydantic ValidationError
        raise ConfigurationError(f"Invalid configuration in {path.name}: {exc}") from exc
    from app.discovery.normalize import set_city_aliases

    set_city_aliases(config.city_aliases)
    return config


@lru_cache(maxsize=8)
def _cached(path: str) -> DiscoveryConfig:
    return _load(Path(path))


def load_discovery_config(settings: Settings | None = None) -> DiscoveryConfig:
    settings = settings or get_settings()
    return _cached(str(settings.resolved_config_dir / DISCOVERY_FILE))
