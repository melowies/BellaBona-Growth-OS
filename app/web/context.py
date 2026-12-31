"""Shared view helpers for the web shell: navigation, label formatting and campaign context."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Campaign
from app.modules.campaigns.service import get_default_campaign

CAMPAIGN_COOKIE = "bb_campaign"

# Grouped navigation. Keys, hrefs and order are the contract the templates and tests rely on.
NAV_GROUPS: list[dict[str, Any]] = [
    {
        "label": "Workspace",
        "entries": [
            {"key": "overview", "label": "Overview", "href": "/", "icon": "layout-dashboard"},
            {"key": "discovery", "label": "Lead Discovery", "href": "/discovery", "icon": "search"},
            {"key": "companies", "label": "Companies", "href": "/companies", "icon": "building"},
        ],
    },
    {
        "label": "Engagement",
        "entries": [
            {"key": "outreach", "label": "Outreach", "href": "/outreach", "icon": "mail"},
            {"key": "voice", "label": "Voice Agent", "href": "/voice", "icon": "mic"},
            {"key": "crm", "label": "CRM", "href": "/crm", "icon": "users"},
        ],
    },
    {
        "label": "Marketing",
        "entries": [
            {"key": "creative", "label": "Creative Studio", "href": "/creative", "icon": "palette"},
            {"key": "lead-magnet", "label": "Lead Magnet", "href": "/lead-magnet", "icon": "magnet"},
        ],
    },
    {
        "label": "Intelligence",
        "entries": [{"key": "analytics", "label": "Analytics", "href": "/analytics", "icon": "chart"}],
    },
    {
        "label": "System",
        "entries": [{"key": "settings", "label": "Settings", "href": "/settings", "icon": "settings"}],
    },
]
NAV: list[dict[str, str]] = [item for group in NAV_GROUPS for item in group["entries"]]
_GROUP_OF = {item["key"]: group["label"] for group in NAV_GROUPS for item in group["entries"]}

_ACRONYMS = {"icp": "ICP", "ai": "AI", "hr": "HR", "ceo": "CEO", "cfo": "CFO", "crm": "CRM",
             "api": "API", "url": "URL", "eur": "EUR", "dm": "DM"}


def humanize(value: Any) -> str:
    """Turn a configuration identifier (``professional_services``) into a readable label."""
    if value is None or value == "":
        return "Unknown"
    words = re.sub(r"[_\-]+", " ", str(value)).strip().split()
    return " ".join(_ACRONYMS.get(w.lower(), w.capitalize()) for w in words)


def group_of(active: str) -> str | None:
    return _GROUP_OF.get(active)


def list_campaign_options(session: Session) -> list[Campaign]:
    return list(session.scalars(select(Campaign).order_by(Campaign.is_default.desc(), Campaign.id)))


def resolve_campaign(request: Request, session: Session) -> Campaign | None:
    """The campaign the user selected (cookie), else the default one.

    A stale or tampered cookie falls back to the default campaign instead of failing.
    """
    raw = request.cookies.get(CAMPAIGN_COOKIE)
    if raw and raw.isdigit():
        campaign = session.get(Campaign, int(raw))
        if campaign is not None:
            return campaign
    return get_default_campaign(session)


def safe_next(target: str | None) -> str:
    """Only allow same-site relative redirects."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return "/"
