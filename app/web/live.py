"""Small live functions of the public demo, which cannot run the local model or render files. The local application has its own."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_config_dep, get_settings_dep
from app.api.origin import require_own_origin
from app.core.config_loader import AppConfig
from app.core.errors import NotFoundError
from app.demo import voices
from app.discovery.config import load_discovery_config
from app.discovery.providers.overpass import parse_elements
from app.modules.creative.claims import claim_problems
from app.modules.creative.config import load_creative_config, with_offer
from app.settings import Settings

logger = logging.getLogger(__name__)


def demo_only(request: Request) -> None:
    if not getattr(request.app.state, "demo", False):
        raise NotFoundError("This function exists only in the public demo")


router = APIRouter(include_in_schema=False, dependencies=[Depends(demo_only), Depends(require_own_origin)])
AppSettings = Annotated[Settings, Depends(get_settings_dep)]
Config = Annotated[AppConfig, Depends(get_config_dep)]
_KEY = r"^[a-z0-9_]{1,80}$"


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    persona: str = Field(pattern=_KEY)
    angle: str = Field(pattern=_KEY)
    hook: str = Field(pattern=_KEY)
    language: Literal["de", "en"]
    headline: str = Field(default="", max_length=60)
    subline: str = Field(default="", max_length=100)


@lru_cache(maxsize=1)
def _art_templates() -> Environment:
    return Environment(loader=FileSystemLoader(Path(__file__).parents[1] / "modules" / "creative" / "templates"), autoescape=True)


@router.post("/creative-draft")
def creative_draft(body: DraftRequest, settings: AppSettings, app_config: Config) -> Any:
    """The texts and drawing for one advert. The browser draws it; nothing is stored."""
    config = with_offer(load_creative_config(settings, body.language), app_config.offer)
    angle = config.angle(body.angle)
    config.hook(body.hook)
    headline = body.headline or angle.headlines[body.hook]
    subline = body.subline or config.persona_line(body.persona)
    # Only what the visitor wrote is checked: the prepared texts were checked when they were configured.
    problems = [p for text in (body.headline, body.subline) if text for p in claim_problems(text, config)]
    if problems:
        return JSONResponse({"detail": "This text makes a claim an advert may not make.", "problems": problems}, status_code=422)
    facts = [config.fact(key) for key in angle.facts]
    return {
        "headline": headline, "subline": subline, "own_headline": bool(body.headline), "own_subline": bool(body.subline),
        "facts": [{"title": f.title, "text": f.text} for f in facts], "cta": config.cta,
        "fiction": config.fiction_label if angle.fictional else "", "theme": angle.theme,
        "art": str(_art_templates().get_template("_art.html").module.art(angle.art)),
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


# ------------------------------------------------------------------ live company search (OpenStreetMap)
# Deliberately small: the configured cities only, a tight radius, a few results, one request to the public service at a time.
ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter")
RADIUS_KM, RESULTS, CACHE_SECONDS, PAUSE_SECONDS, ANSWER_BYTES = 1.0, 25, 600, 10, 400_000
_found: dict[str, tuple[float, dict[str, Any]]] = {}
_asking = threading.Lock()
_last_request = 0.0
BUSY = "The public map service was just asked. Try again in a few seconds."


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    city: str = Field(pattern=_KEY)


def _overpass(query: str, settings: Settings) -> list[dict[str, Any]]:
    """The elements the public service answers with. Raises ValueError if no endpoint gives a usable answer."""
    for endpoint in ENDPOINTS:
        try:
            with httpx.stream("POST", endpoint, data={"data": query}, timeout=20, headers={"User-Agent": load_discovery_config(settings).http.user_agent, "Accept": "application/json"}) as answer:
                answer.raise_for_status()
                body = bytearray()
                for chunk in answer.iter_bytes():
                    body += chunk
                    if len(body) > ANSWER_BYTES:
                        raise ValueError("answer too large")
            return json.loads(bytes(body))["elements"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("Live search failed at %s: %s", endpoint.split("/")[2], exc)
    raise ValueError("no endpoint answered")


def _held(city: str) -> dict[str, Any] | None:
    held = _found.get(city)
    return held[1] | {"cached": True} if held and time.monotonic() - held[0] < CACHE_SECONDS else None


@router.post("/discovery-live")
def discovery_live(body: SearchRequest, settings: AppSettings, app_config: Config) -> Any:
    """Offices OpenStreetMap lists near the centre of a city, asked now. Nothing is stored in the company list."""
    global _last_request
    city = next((c for c in app_config.cities.cities if c.key == body.city), None)
    if city is None:
        raise NotFoundError("Unknown city")
    if held := _held(city.key):
        return held
    # One request at a time, and nobody waits in line: waiting visitors would block the small server.
    if not _asking.acquire(blocking=False):
        return JSONResponse({"detail": BUSY}, status_code=429)
    try:
        now = time.monotonic()
        if now - _last_request < PAUSE_SECONDS:
            return JSONResponse({"detail": BUSY}, status_code=429)
        _last_request = now
        query = (f'[out:json][timeout:15];nwr(around:{int(RADIUS_KM * 1000)},{city.latitude:.5f},{city.longitude:.5f})["office"]["name"];'
                 f"out center tags {RESULTS};")
        try:
            elements = _overpass(query, settings)
        except ValueError:
            return JSONResponse({"detail": "The public map service does not answer. Nothing was found or invented. Try again later."}, status_code=503)
        result = {
            "city": city.name, "radius_km": RADIUS_KM, "limit": RESULTS, "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "companies": [{"name": c.name, "kind": c.tags.get("office", ""), "address": ", ".join(p for p in (" ".join(filter(None, (c.street, c.housenumber))), c.postcode) if p),
                           "website": c.website, "source": c.source_url} for c in parse_elements(elements)],
        }
        _found[city.key] = (now, result)
        return result | {"cached": False}
    finally:
        _asking.release()


class SentenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=600)
    language: Literal["de", "en"]


@router.post("/voice-sounds")
def voice_sounds(body: SentenceRequest) -> dict[str, Any]:
    """The sound codes of one sentence of the agent. Nothing is stored."""
    return voices.sounds(body.text, body.language)
