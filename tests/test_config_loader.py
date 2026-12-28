from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.core.config_loader import (
    campaign_defaults_for_city,
    clear_config_cache,
    get_config,
    load_config,
    sanitize_providers,
    select_city,
)
from app.core.errors import ConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"


def test_config_loads_cities_with_nuremberg_default() -> None:
    config = load_config(CONFIG_DIR)
    assert config.cities.default_city == "nuremberg"
    assert config.cities.keys() == ["nuremberg", "berlin", "hamburg"]

    nuremberg = config.cities.select()
    assert nuremberg.name == "Nuremberg"
    assert nuremberg.country_code == "DE"
    assert nuremberg.search_radius_km == 25
    assert nuremberg.latitude == pytest.approx(49.4521)
    assert nuremberg.longitude == pytest.approx(11.0767)

    berlin = config.cities.get_city("berlin")
    assert berlin.name == "Berlin"
    assert berlin.search_radius_km == 25

    hamburg = config.cities.get_city("hamburg")
    assert hamburg.name == "Hamburg"
    assert hamburg.search_radius_km == 20


def test_campaign_defaults_match_phase_one_brief() -> None:
    config = load_config(CONFIG_DIR)
    defaults = config.campaign_defaults
    assert defaults.city == "nuremberg"
    assert defaults.min_employees == 50
    assert defaults.target_qualified_leads == 20
    assert defaults.duration_days == 30
    assert defaults.meal_price_min_eur == pytest.approx(7.90)
    assert defaults.meal_price_max_eur == pytest.approx(10.40)
    assert defaults.weekly_menu_dishes == 25
    # Phase 2 aligned the defaults with the case study. Phase 1 keys stay (additive change).
    for legacy in ("manufacturing", "logistics", "healthcare", "it_services", "professional_services", "finance_insurance"):
        assert legacy in defaults.target_industries
    for legacy in ("hr_benefits", "office_workplace", "finance_controlling"):
        assert legacy in defaults.persona_keys


def test_offer_has_no_fabricated_value_props() -> None:
    config = load_config(CONFIG_DIR)
    offer = config.offer
    assert offer.product_name == "Bella&Bona"
    assert offer.currency == "EUR"
    assert offer.meal_price_min_eur == pytest.approx(7.90)
    assert offer.meal_price_max_eur == pytest.approx(10.40)
    assert offer.weekly_menu_dishes == 25
    assert offer.facts_status == "unverified_brief"
    assert offer.value_props == []


def test_scoring_weights_sum_to_100_and_thresholds_apply() -> None:
    config = load_config(CONFIG_DIR)
    scoring = config.scoring
    assert scoring.weights.total() == pytest.approx(100.0)
    assert scoring.weights.icp_fit == 30
    assert scoring.weights.company_size == 20
    assert scoring.weights.buying_signals == 25
    assert scoring.weights.evidence_quality == 15
    assert scoring.weights.persona_access == 10
    assert scoring.thresholds.hot == 70
    assert scoring.thresholds.warm == 45
    assert scoring.tier_for(70) == "hot"
    assert scoring.tier_for(45) == "warm"
    assert scoring.tier_for(44) == "cold"


def test_industries_and_personas_present() -> None:
    config = load_config(CONFIG_DIR)
    assert sorted(config.industries.keys()) == sorted(config.industries.default_target_industries)
    assert len(config.industries.keys()) == 10
    assert set(config.personas.keys()) >= {"hr_benefits", "office_workplace", "finance_controlling"}
    assert len(config.personas.keys()) == 6
    for persona in config.personas.personas:
        assert persona.language == "de"
        assert persona.purchasing_decision_maker_by_title is False


def test_city_switching_helper_changes_city_and_radius() -> None:
    config = load_config(CONFIG_DIR)
    nuremberg = select_city(config)
    assert nuremberg.key == "nuremberg"

    berlin = select_city(config, "berlin")
    assert berlin.key == "berlin"
    assert berlin.name == "Berlin"
    assert berlin.search_radius_km == 25

    hamburg = select_city(config, "hamburg")
    assert hamburg.key == "hamburg"
    assert hamburg.search_radius_km == 20

    defaults = campaign_defaults_for_city(config, "hamburg")
    assert defaults["city"] == "hamburg"
    assert defaults["search_radius_km"] == 20
    assert defaults["min_employees"] == 50
    assert "Hamburg" in defaults["name"]

    with pytest.raises(ConfigurationError):
        select_city(config, "munich")


def test_provider_sanitisation_returns_names_and_flags_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-value")
    config = load_config(CONFIG_DIR)
    sanitized = sanitize_providers(config.providers)

    assert sanitized["mode"] == "disabled"
    assert sanitized["active_provider"] is None
    assert sanitized["active_model"] is None
    assert sanitized["configured"] is False
    provider_keys = [provider["key"] for provider in sanitized["providers"]]
    assert provider_keys == ["gemini", "openai", "anthropic"]
    for provider in sanitized["providers"]:
        assert set(provider) == {"key", "label", "env_var", "enabled"}
        assert provider["enabled"] is False
        assert provider["env_var"].endswith("_API_KEY")
    assert "super-secret-value" not in json.dumps(sanitized)


def test_invalid_scoring_weights_are_rejected(tmp_path: Path) -> None:
    config_copy = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, config_copy)
    scoring_path = config_copy / "scoring.yaml"
    scoring_path.write_text(
        scoring_path.read_text(encoding="utf-8").replace("icp_fit: 30", "icp_fit: 31"),
        encoding="utf-8",
    )
    clear_config_cache()
    with pytest.raises(ConfigurationError, match="sum to exactly 100"):
        load_config(config_copy)


def test_unknown_campaign_city_is_rejected(tmp_path: Path) -> None:
    config_copy = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, config_copy)
    campaign_path = config_copy / "campaign_defaults.yaml"
    campaign_path.write_text(
        campaign_path.read_text(encoding="utf-8").replace("city: nuremberg", "city: munich"),
        encoding="utf-8",
    )
    clear_config_cache()
    with pytest.raises(ConfigurationError, match="munich"):
        load_config(config_copy)


def test_missing_config_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="Configuration file not found"):
        load_config(tmp_path)


def test_enabled_provider_is_rejected_in_disabled_mode(tmp_path: Path) -> None:
    config_copy = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, config_copy)
    providers_path = config_copy / "providers.yaml"
    providers_path.write_text(
        providers_path.read_text(encoding="utf-8").replace("enabled: false", "enabled: true", 1),
        encoding="utf-8",
    )
    clear_config_cache()
    with pytest.raises(ConfigurationError, match="cannot be enabled"):
        load_config(config_copy)


def test_get_config_uses_default_config_dir() -> None:
    config = get_config()
    assert config.cities.default_city == "nuremberg"
