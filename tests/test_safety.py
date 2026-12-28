from __future__ import annotations

import pytest

from app.core.safety import (
    PROHIBITED_EXTERNAL_ACTIONS,
    OutboundAction,
    OutboundActionBlocked,
    assert_external_action_allowed,
    describe_simulation,
    normalize_outbound_action,
)
from app.settings import Settings


@pytest.fixture
def simulation_settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        simulation_mode=True,
        log_dir=str(tmp_path / "logs"),
    )


def test_simulation_mode_defaults_to_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SIMULATION_MODE", raising=False)
    settings = Settings(_env_file=None)
    assert settings.simulation_mode is True


def test_prohibited_actions_match_phase_one_policy() -> None:
    assert {action.value for action in PROHIBITED_EXTERNAL_ACTIONS} == {
        "email_send",
        "linkedin_message",
        "outbound_call",
        "ad_publish",
    }


@pytest.mark.parametrize("action", list(OutboundAction))
def test_outbound_actions_are_blocked_in_simulation_mode(action: OutboundAction, simulation_settings: Settings) -> None:
    with pytest.raises(OutboundActionBlocked) as exc_info:
        assert_external_action_allowed(action, simulation_settings)
    assert exc_info.value.code == "outbound_action_blocked"
    assert action.value in str(exc_info.value)
    assert "Simulation mode" in str(exc_info.value)


@pytest.mark.parametrize("action", ["email_send", "linkedin_message", "outbound_call", "ad_publish"])
def test_string_actions_are_blocked_in_simulation_mode(action: str, simulation_settings: Settings) -> None:
    with pytest.raises(OutboundActionBlocked):
        assert_external_action_allowed(action, simulation_settings, context="unit-test")


def test_outbound_actions_stay_blocked_outside_simulation_mode(simulation_settings: Settings) -> None:
    live_like_settings = simulation_settings.model_copy(update={"simulation_mode": False})
    with pytest.raises(OutboundActionBlocked) as exc_info:
        assert_external_action_allowed(OutboundAction.EMAIL_SEND, live_like_settings)
    assert "prohibited in Phase 1" in str(exc_info.value)


def test_safety_check_fails_closed_when_simulation_flag_missing() -> None:
    class _Bare:
        pass

    with pytest.raises(OutboundActionBlocked):
        assert_external_action_allowed("email_send", _Bare())  # type: ignore[arg-type]


def test_unknown_action_raises_value_error(simulation_settings: Settings) -> None:
    with pytest.raises(ValueError, match="Unknown outbound action"):
        normalize_outbound_action("fax_send")
    with pytest.raises(ValueError):
        assert_external_action_allowed("fax_send", simulation_settings)


def test_describe_simulation_reports_policy(simulation_settings: Settings) -> None:
    description = describe_simulation(simulation_settings)
    assert description["enabled"] is True
    assert description["mode"] == "simulation"
    assert description["outbound_actions_allowed"] is False
    assert description["prohibited_external_actions"] == [
        "email_send",
        "linkedin_message",
        "outbound_call",
        "ad_publish",
    ]
    assert "Simulation mode is ON" in description["description"]

    live_like = simulation_settings.model_copy(update={"simulation_mode": False})
    live_description = describe_simulation(live_like)
    assert live_description["enabled"] is False
    assert live_description["mode"] == "live"
    assert live_description["outbound_actions_allowed"] is False
