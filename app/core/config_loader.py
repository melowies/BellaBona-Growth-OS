from __future__ import annotations

import math
from datetime import date
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.errors import ConfigurationError
from app.settings import PROJECT_ROOT, Settings, get_settings

ModelT = TypeVar("ModelT", bound=BaseModel)

CITIES_FILE = "cities.yaml"
INDUSTRIES_FILE = "industries.yaml"
PERSONAS_FILE = "personas.yaml"
SCORING_FILE = "scoring.yaml"
OFFER_FILE = "offer.yaml"
CAMPAIGN_DEFAULTS_FILE = "campaign_defaults.yaml"
PROVIDERS_FILE = "providers.yaml"

LOCAL_PROVIDER_KEYS = ("ollama",)


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CitySource(ConfigModel):
    """A source about one city that research must not read, with the reason. Sources that are on: research.yaml."""

    label: str
    quality: Literal["register", "directory", "press"]
    terms_url: str
    terms_checked_on: date
    disabled_reason: str = Field(min_length=1)


class CitySearchSource(ConfigModel):
    """A website about one city that research searches for the companies there, for example a business blog of the city."""

    label: str
    quality: Literal["register", "directory", "press"] = "press"
    licence: str = Field(min_length=1)
    terms_url: str
    terms_checked_on: date
    adapter: Literal["wordpress"] = "wordpress"
    address: str
    search_url: str
    kind: str = "press"


class CityConfig(ConfigModel):
    key: str
    name: str
    country: str
    country_code: str
    latitude: float
    longitude: float
    search_radius_km: int = Field(gt=0)
    language: str = "de"
    timezone: str = "Europe/Berlin"
    # Both are no part of a campaign.
    search_sources: dict[str, CitySearchSource] = Field(default_factory=dict, exclude=True)
    disabled_sources: dict[str, CitySource] = Field(default_factory=dict, exclude=True)


class CitiesConfig(ConfigModel):
    default_city: str
    cities: list[CityConfig]

    @model_validator(mode="after")
    def _validate_cities(self) -> CitiesConfig:
        keys = [city.key for city in self.cities]
        if len(set(keys)) != len(keys):
            raise ValueError("City keys must be unique")
        if self.default_city not in keys:
            raise ValueError(
                f"default_city '{self.default_city}' is not defined in cities ({', '.join(keys)})"
            )
        return self

    def keys(self) -> list[str]:
        return [city.key for city in self.cities]

    def get_city(self, city_key: str) -> CityConfig:
        for city in self.cities:
            if city.key == city_key:
                return city
        raise ConfigurationError(
            f"Unknown city '{city_key}'. Available cities: {', '.join(self.keys())}"
        )

    def select(self, city_key: str | None = None) -> CityConfig:
        return self.get_city(city_key or self.default_city)


class IndustryConfig(ConfigModel):
    key: str
    label_en: str
    label_de: str
    description: str
    discovery_hints: list[str] = Field(default_factory=list)


class IndustriesConfig(ConfigModel):
    default_target_industries: list[str]
    industries: list[IndustryConfig]

    @model_validator(mode="after")
    def _validate_industries(self) -> IndustriesConfig:
        keys = [industry.key for industry in self.industries]
        if len(set(keys)) != len(keys):
            raise ValueError("Industry keys must be unique")
        unknown = [key for key in self.default_target_industries if key not in keys]
        if unknown:
            raise ValueError(
                f"default_target_industries references unknown industries: {', '.join(unknown)}"
            )
        return self

    def keys(self) -> list[str]:
        return [industry.key for industry in self.industries]

    def get_industry(self, industry_key: str) -> IndustryConfig:
        for industry in self.industries:
            if industry.key == industry_key:
                return industry
        raise ConfigurationError(f"Unknown industry '{industry_key}'")


class PersonaConfig(ConfigModel):
    key: str
    title_de: str
    title_en: str
    department: str
    typical_roles: list[str] = Field(default_factory=list)
    pains: list[str] = Field(default_factory=list)
    goals: list[str] = Field(default_factory=list)
    preferred_channels: list[str] = Field(default_factory=list)
    language: str = "de"
    purchasing_decision_maker_by_title: bool = False


class PersonasConfig(ConfigModel):
    personas: list[PersonaConfig]

    @model_validator(mode="after")
    def _validate_personas(self) -> PersonasConfig:
        keys = [persona.key for persona in self.personas]
        if len(set(keys)) != len(keys):
            raise ValueError("Persona keys must be unique")
        return self

    def keys(self) -> list[str]:
        return [persona.key for persona in self.personas]

    def get_persona(self, persona_key: str) -> PersonaConfig:
        for persona in self.personas:
            if persona.key == persona_key:
                return persona
        raise ConfigurationError(f"Unknown persona '{persona_key}'")


class ScoringWeights(ConfigModel):
    icp_fit: float = Field(ge=0)
    company_size: float = Field(ge=0)
    buying_signals: float = Field(ge=0)
    evidence_quality: float = Field(ge=0)
    persona_access: float = Field(ge=0)

    @model_validator(mode="after")
    def _validate_total(self) -> ScoringWeights:
        total = self.total()
        if not math.isclose(total, 100.0, abs_tol=1e-6):
            raise ValueError(f"Scoring weights must sum to exactly 100, got {total}")
        return self

    def total(self) -> float:
        return (
            self.icp_fit
            + self.company_size
            + self.buying_signals
            + self.evidence_quality
            + self.persona_access
        )


class ScoreThresholds(ConfigModel):
    hot: float = Field(ge=0, le=100)
    warm: float = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> ScoreThresholds:
        if self.hot <= self.warm:
            raise ValueError("Threshold 'hot' must be greater than threshold 'warm'")
        return self


class ScoringConfig(ConfigModel):
    version: str
    weights: ScoringWeights
    thresholds: ScoreThresholds

    def tier_for(self, score: float) -> str:
        if score >= self.thresholds.hot:
            return "hot"
        if score >= self.thresholds.warm:
            return "warm"
        return "cold"


class OfferConfig(ConfigModel):
    product_name: str
    category: str
    currency: str = "EUR"
    meal_price_min_eur: float = Field(gt=0)
    meal_price_max_eur: float = Field(gt=0)
    weekly_menu_dishes: int = Field(gt=0)
    facts_status: str = "unverified_brief"
    value_props: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_price_range(self) -> OfferConfig:
        if self.meal_price_max_eur < self.meal_price_min_eur:
            raise ValueError("meal_price_max_eur must be greater than or equal to meal_price_min_eur")
        return self


class CampaignDefaults(ConfigModel):
    default_name_template: str
    city: str
    min_employees: int = Field(gt=0)
    target_qualified_leads: int = Field(gt=0)
    duration_days: int = Field(gt=0)
    meal_price_min_eur: float = Field(gt=0)
    meal_price_max_eur: float = Field(gt=0)
    weekly_menu_dishes: int = Field(gt=0)
    target_industries: list[str]
    persona_keys: list[str]
    # Display-only ICP statements; "{city}" is replaced with the selected city name.
    ideal_customer_profile: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_campaign_defaults(self) -> CampaignDefaults:
        if self.meal_price_max_eur < self.meal_price_min_eur:
            raise ValueError("meal_price_max_eur must be greater than or equal to meal_price_min_eur")
        if not self.target_industries:
            raise ValueError("target_industries must not be empty")
        if not self.persona_keys:
            raise ValueError("persona_keys must not be empty")
        return self


class ProviderConfig(ConfigModel):
    key: str
    label: str
    env_var: str
    enabled: bool = False


class LocalRuntimeConfig(ConfigModel):
    """A model runtime on this machine. Anything but a loopback address is rejected."""

    base_url: str = "http://127.0.0.1:11434"
    timeout_seconds: float = Field(default=180, gt=0, le=1800)
    max_retries: int = Field(default=2, ge=0, le=5)
    context_tokens: int = Field(default=8192, ge=1024, le=262144)
    keep_alive: str = "10m"

    @field_validator("base_url")
    @classmethod
    def _require_loopback(cls, value: str) -> str:
        parts = urlsplit(value.strip())
        if parts.scheme != "http" or parts.username or parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ValueError("local.base_url must look like http://127.0.0.1:11434")
        host = parts.hostname or ""
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback:
            raise ValueError(f"local.base_url must be a loopback address, got '{host}'")
        return value.strip().rstrip("/")


class ProvidersConfig(ConfigModel):
    mode: Literal["disabled", "local"] = "disabled"
    active_provider: str | None = None
    active_model: str | None = None
    local: LocalRuntimeConfig = Field(default_factory=LocalRuntimeConfig)
    # Cloud providers: an extension point only, so none may be enabled in any mode.
    providers: list[ProviderConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_mode(self) -> ProvidersConfig:
        keys = [provider.key for provider in self.providers]
        if len(set(keys)) != len(keys):
            raise ValueError("Provider keys must be unique")
        enabled = [provider.key for provider in self.providers if provider.enabled]
        if enabled:
            raise ValueError(f"Cloud providers cannot be enabled: {', '.join(enabled)}")
        if self.mode == "disabled":
            if self.active_provider is not None:
                raise ValueError("active_provider must be null while provider mode is disabled")
            if self.active_model is not None:
                raise ValueError("active_model must be null while provider mode is disabled")
            return self
        if self.active_provider not in LOCAL_PROVIDER_KEYS:
            raise ValueError(
                f"active_provider must be one of {', '.join(LOCAL_PROVIDER_KEYS)} in local mode, "
                f"got '{self.active_provider}'"
            )
        if not self.active_model:
            raise ValueError("active_model is required in local mode")
        # Ollama forwards models tagged "cloud" to its hosted service, even through the local address.
        if self.active_model.lower().endswith(("-cloud", ":cloud")):
            raise ValueError(f"active_model '{self.active_model}' is a cloud model, not a local one")
        return self


class AppConfig(ConfigModel):
    cities: CitiesConfig
    industries: IndustriesConfig
    personas: PersonasConfig
    scoring: ScoringConfig
    offer: OfferConfig
    campaign_defaults: CampaignDefaults
    providers: ProvidersConfig

    @model_validator(mode="after")
    def _validate_cross_references(self) -> AppConfig:
        city_keys = set(self.cities.keys())
        industry_keys = set(self.industries.keys())
        persona_keys = set(self.personas.keys())

        defaults = self.campaign_defaults
        if defaults.city not in city_keys:
            raise ValueError(
                f"campaign_defaults.city '{defaults.city}' is not defined in cities.yaml"
            )

        missing_industries = [key for key in defaults.target_industries if key not in industry_keys]
        if missing_industries:
            raise ValueError(
                "campaign_defaults.target_industries references unknown industries: "
                + ", ".join(missing_industries)
            )

        missing_personas = [key for key in defaults.persona_keys if key not in persona_keys]
        if missing_personas:
            raise ValueError(
                "campaign_defaults.persona_keys references unknown personas: "
                + ", ".join(missing_personas)
            )
        return self


def resolve_config_dir(config_dir: str | Path | None = None) -> Path:
    if config_dir is None:
        config_dir = get_settings().config_dir
    path = Path(config_dir)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def _read_yaml_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigurationError(f"Configuration file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.load(handle, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid YAML in {path.name}: {exc}") from exc
    except OSError as exc:
        raise ConfigurationError(f"Could not read configuration file {path}: {exc}") from exc
    if data is None:
        raise ConfigurationError(f"Configuration file is empty: {path.name}")
    if not isinstance(data, dict):
        raise ConfigurationError(f"Configuration file {path.name} must contain a YAML mapping")
    return data


def _load_model(path: Path, model: type[ModelT]) -> ModelT:
    data = _read_yaml_file(path)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ConfigurationError(f"Invalid configuration in {path.name}: {exc}") from exc


@lru_cache(maxsize=16)
def _load_config_cached(config_dir: str) -> AppConfig:
    base = Path(config_dir)
    cities = _load_model(base / CITIES_FILE, CitiesConfig)
    industries = _load_model(base / INDUSTRIES_FILE, IndustriesConfig)
    personas = _load_model(base / PERSONAS_FILE, PersonasConfig)
    scoring = _load_model(base / SCORING_FILE, ScoringConfig)
    offer = _load_model(base / OFFER_FILE, OfferConfig)
    campaign_defaults = _load_model(base / CAMPAIGN_DEFAULTS_FILE, CampaignDefaults)
    providers = _load_model(base / PROVIDERS_FILE, ProvidersConfig)
    try:
        return AppConfig(
            cities=cities,
            industries=industries,
            personas=personas,
            scoring=scoring,
            offer=offer,
            campaign_defaults=campaign_defaults,
            providers=providers,
        )
    except ValidationError as exc:
        raise ConfigurationError(f"Invalid configuration cross-references: {exc}") from exc


def load_config(config_dir: str | Path | None = None) -> AppConfig:
    resolved = resolve_config_dir(config_dir)
    if not resolved.is_dir():
        raise ConfigurationError(f"Configuration directory not found: {resolved}")
    return _load_config_cached(str(resolved))


def get_config(config_dir: str | Path | None = None) -> AppConfig:
    return load_config(config_dir)


def clear_config_cache() -> None:
    _load_config_cached.cache_clear()


def select_city(config: AppConfig, city_key: str | None = None) -> CityConfig:
    return config.cities.select(city_key)


def campaign_defaults_for_city(config: AppConfig, city_key: str | None = None) -> dict[str, Any]:
    city = select_city(config, city_key)
    defaults = config.campaign_defaults
    return {
        "name": defaults.default_name_template.format(city=city.name),
        "city": city.key,
        "country": city.country,
        "country_code": city.country_code,
        "latitude": city.latitude,
        "longitude": city.longitude,
        "search_radius_km": city.search_radius_km,
        "language": city.language,
        "min_employees": defaults.min_employees,
        "target_qualified_leads": defaults.target_qualified_leads,
        "duration_days": defaults.duration_days,
        "meal_price_min_eur": defaults.meal_price_min_eur,
        "meal_price_max_eur": defaults.meal_price_max_eur,
        "weekly_menu_dishes": defaults.weekly_menu_dishes,
        "target_industries": list(defaults.target_industries),
        "persona_keys": list(defaults.persona_keys),
        "ideal_customer_profile": [
            line.replace("{city}", city.name) for line in defaults.ideal_customer_profile
        ],
    }


def sanitize_providers(providers: ProvidersConfig) -> dict[str, Any]:
    return {
        "mode": providers.mode,
        "active_provider": providers.active_provider,
        "active_model": providers.active_model,
        # Configured, not reachable: health is only known by asking the provider.
        "configured": providers.mode != "disabled",
        "providers": [
            {
                "key": provider.key,
                "label": provider.label,
                "env_var": provider.env_var,
                "enabled": provider.enabled,
            }
            for provider in providers.providers
        ],
    }


def config_for_settings(settings: Settings) -> AppConfig:
    return load_config(settings.resolved_config_dir)
