from __future__ import annotations

from typing import Any

from app import __version__
from app.core.config_loader import AppConfig, sanitize_providers
from app.core.safety import describe_simulation
from app.settings import Settings

# phase is None where the plan has not assigned a later phase yet.
MODULES: list[dict[str, Any]] = [
    {"key": "foundation", "label": "Foundation and data model", "status": "implemented", "phase": 1},
    {"key": "qualification", "label": "Qualification gates", "status": "implemented", "phase": 1},
    {"key": "api", "label": "JSON API", "status": "implemented", "phase": 1},
    {"key": "web_shell", "label": "Application shell", "status": "implemented", "phase": 1},
    {"key": "discovery", "label": "Lead discovery", "status": "planned", "phase": None},
    {"key": "scoring", "label": "Lead scoring", "status": "planned", "phase": None},
    {"key": "outreach", "label": "Outreach", "status": "planned", "phase": None},
    {"key": "voice", "label": "Voice agent", "status": "planned", "phase": None},
    {"key": "creative", "label": "Creative studio", "status": "planned", "phase": None},
    {"key": "crm", "label": "CRM workflows", "status": "planned", "phase": None},
    {"key": "lead_magnet", "label": "Lead magnet calculator", "status": "planned", "phase": None},
    {"key": "analytics", "label": "Analytics", "status": "planned", "phase": None},
]


def _dialect(settings: Settings) -> str:
    url = settings.resolved_database_url()
    return url.split(":", 1)[0].split("+", 1)[0]


def build_capabilities(settings: Settings, config: AppConfig) -> dict[str, Any]:
    providers = sanitize_providers(config.providers)
    return {
        "version": __version__,
        "environment": settings.app_env,
        "modules": MODULES,
        "ai": {
            "mode": providers["mode"],
            "active_provider": providers["active_provider"],
            "active_model": providers["active_model"],
            "configured": False,
            "providers": providers["providers"],
        },
        "database": {"dialect": _dialect(settings)},
    }


def build_simulation(settings: Settings) -> dict[str, Any]:
    info = describe_simulation(settings)
    return {
        "enabled": info["enabled"],
        "mode": info["mode"],
        "description": info["description"],
        "prohibited_external_actions": info["prohibited_external_actions"],
        "outbound_actions_allowed": info["outbound_actions_allowed"],
    }
