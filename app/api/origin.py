"""Refuses requests that reach this application under a foreign name or come from a foreign page.

A foreign domain can be pointed to this computer, and the browser then sends that domain as Host and as Origin. So both
are compared with a fixed list, never with each other.
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from app.research.config import load_research_config
from app.settings import Settings

_SAFE_METHODS = frozenset({"GET", "HEAD"})


def allowed_addresses(settings: Settings) -> frozenset[str]:
    names = [name.lower() for name in load_research_config(settings).allowed_hosts]
    with_port = {f"{name}:{settings.app_port}" for name in names}
    return frozenset(with_port | set(names) if settings.app_port == 80 else with_port)


def require_own_origin(request: Request) -> None:
    allowed = allowed_addresses(request.app.state.settings)
    if any(host.lower() not in allowed for host in request.headers.getlist("host") or [""]):
        raise HTTPException(403, "This address is not allowed for research requests")
    for origin in request.headers.getlist("origin"):
        scheme, _, address = origin.lower().partition("://")
        if scheme not in ("http", "https") or address not in allowed:
            raise HTTPException(403, "Requests from other websites are not allowed")
    if request.method not in _SAFE_METHODS:
        # A form of a foreign page cannot send this type without asking the browser for permission first.
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Send the request as application/json")
