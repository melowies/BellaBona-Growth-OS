from __future__ import annotations

from enum import Enum
from typing import Any

from app.core.errors import GrowthOSError
from app.settings import Settings


class OutboundActionBlocked(GrowthOSError):
    code = "outbound_action_blocked"
    http_status = 403


class OutboundAction(str, Enum):
    EMAIL_SEND = "email_send"
    LINKEDIN_MESSAGE = "linkedin_message"
    OUTBOUND_CALL = "outbound_call"
    AD_PUBLISH = "ad_publish"


PROHIBITED_EXTERNAL_ACTIONS: frozenset[OutboundAction] = frozenset(OutboundAction)


def normalize_outbound_action(action: OutboundAction | str) -> OutboundAction:
    if isinstance(action, OutboundAction):
        return action
    try:
        return OutboundAction(action)
    except ValueError:
        raise ValueError(
            f"Unknown outbound action '{action}'. Expected one of: "
            f"{', '.join(a.value for a in OutboundAction)}"
        ) from None


def assert_external_action_allowed(
    action: OutboundAction | str,
    settings: Settings,
    *,
    context: str | None = None,
) -> None:
    normalized = normalize_outbound_action(action)
    if normalized not in PROHIBITED_EXTERNAL_ACTIONS:
        return

    simulation_mode = bool(getattr(settings, "simulation_mode", True))
    if simulation_mode:
        reason = "Simulation mode is enabled"
    else:
        reason = "Outbound actions are prohibited in Phase 1"
    message = f"{reason}: outbound action '{normalized.value}' is blocked"
    if context:
        message = f"{message} ({context})"
    raise OutboundActionBlocked(
        message,
        details={"action": normalized.value, "simulation_mode": simulation_mode},
    )


def describe_simulation(settings: Settings) -> dict[str, Any]:
    enabled = bool(settings.simulation_mode)
    return {
        "enabled": enabled,
        "mode": "simulation" if enabled else "live",
        "prohibited_external_actions": [action.value for action in OutboundAction],
        "outbound_actions_allowed": False,
        "description": (
            "Simulation mode is ON: outbound actions are blocked and simulated records are excluded from real metrics."
            if enabled
            else "Simulation mode is OFF, but outbound actions remain prohibited in Phase 1."
        ),
    }
