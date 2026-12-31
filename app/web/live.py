"""Small live functions of the public demo, which cannot run the local model or render files. The local application has its own."""

from __future__ import annotations

import json
import logging
import os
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
from app import i18n
from app.demo import voices
from app.discovery import quick
from app.discovery.config import load_discovery_config
from app.discovery.providers.overpass import parse_elements, parse_photon
from app.discovery.types import RawCandidate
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


# ------------------------------------------------------------------ quick company search (OpenStreetMap)
# Deliberately small: two bounded map queries per city, one request to the public service at a time. No website is read
# and no model is asked. Answers are held in memory for ten minutes and never stored, as the privacy notice says.
ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter")
PHOTON_URL = "https://photon.komoot.io/reverse"
CACHE_SECONDS, PAUSE_SECONDS, ANSWER_BYTES = 600, 5, 900_000
_found: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_asking = threading.Lock()
_last_request = 0.0
BUSY = "The public map service was just asked. Try again in a few seconds."
NO_ANSWER = "The public map service does not answer. Nothing was found or invented. Try again later."

# The router of the quick search serves the local application too.
search_router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str = Field(min_length=2, max_length=60)
    stage: Literal["near", "wide"] = "near"


def _ask_service(method: str, url: str, settings: Settings, **kwargs: Any) -> dict[str, Any]:
    """The JSON a public map service answers with, at most ANSWER_BYTES of it."""
    headers = {"User-Agent": load_discovery_config(settings).http.user_agent, "Accept": "application/json"}
    with httpx.stream(method, url, timeout=14, headers=headers, **kwargs) as answer:
        answer.raise_for_status()
        body = bytearray()
        for chunk in answer.iter_bytes():
            body += chunk
            if len(body) > ANSWER_BYTES:
                raise ValueError("answer too large")
    return json.loads(bytes(body))


def _overpass(text: str, settings: Settings) -> list[dict[str, Any]]:
    """The elements the public service answers with. Raises ValueError if no endpoint gives a usable answer."""
    for endpoint in ENDPOINTS:
        try:
            answer = _ask_service("POST", endpoint, settings, data={"data": text})
            if not answer["elements"] and answer.get("remark"):
                raise ValueError(answer["remark"])  # a server that gave up answers with nothing and a remark
            return answer["elements"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("Live search failed at %s: %s", endpoint.split("/")[2], exc)
    raise ValueError("no endpoint answered")


def _photon(place: quick.Place, stage: str, settings: Settings) -> list[RawCandidate]:
    """A second, independent search service over the same map data."""
    radius, limit = quick.STAGES[stage]
    params = {"lat": f"{place.latitude:.5f}", "lon": f"{place.longitude:.5f}", "osm_tag": "office", "radius": f"{radius:g}", "limit": str(limit)}
    try:
        return parse_photon(_ask_service("GET", PHOTON_URL, settings, params=params)["features"])
    except (httpx.HTTPError, KeyError) as exc:
        raise ValueError(str(exc)) from exc


def ask_now(place: quick.Place, stage: str, settings: Settings) -> dict[str, Any]:
    """One live answer, ranked. Raises ValueError when no service answers."""
    provider = "OpenStreetMap Overpass"
    try:
        candidates = parse_elements(_overpass(quick.query(place, stage), settings))
    except ValueError:
        # Off in the public demo until its privacy notice names this second service.
        if os.environ.get("DEMO_PHOTON_FALLBACK") != "1":
            raise
        provider, candidates = "Photon (OpenStreetMap data)", _photon(place, stage, settings)
    companies, excluded = quick.rank(candidates, place, load_discovery_config(settings))
    return {"provider": provider, "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"), "radius_km": quick.STAGES[stage][0],
            "companies": companies, "excluded": excluded}


def _places(settings: Settings) -> Path:
    return settings.resolved_config_dir / "places.json"


def saved_copy(place: quick.Place, app_config: AppConfig, settings: Settings) -> dict[str, Any] | None:
    """The dated copy of one search that ships with the configuration (scripts/refresh_map_snapshots.py)."""
    names = {quick.fold(n) for n in (place.name, *place.aliases)}
    for city in app_config.cities.cities:
        if quick.fold(city.name) not in names:
            continue
        try:
            return json.loads((settings.resolved_config_dir / "map_snapshots" / f"{city.key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    return None


def _shown(result: dict[str, Any], app_config: AppConfig) -> dict[str, Any]:
    """Reasons in words, in the language of the page. The held answer keeps codes."""
    german = i18n.language() == "de"
    industries = {x.key: x.label_de if german else x.label_en for x in app_config.industries.industries}
    words = {"legal_form": i18n._("Legal form in the name"), "website": i18n._("Website listed"), "works": i18n._("Production site on the map")}

    def reason(code: str) -> str:
        if code.startswith("industry:"):
            key = code.split(":", 1)[1]
            return industries.get(key) or key.replace("_", " ")
        return words.get(code, code)

    return result | {"companies": [c | {"reasons": [reason(r) for r in c["reasons"]]} for c in result["companies"]]}


@search_router.post("/discovery-live")
def discovery_live(body: SearchRequest, settings: AppSettings, app_config: Config) -> Any:
    """Companies the map lists around the centre of a typed city, preliminary ranked. Nothing enters the company list.

    `mode` says where the answer comes from: "live" was asked for this request or in the last ten minutes,
    "saved" is the dated copy shipped with the application because no map service answered."""
    global _last_request
    place, suggestions = quick.find_place(body.city, _places(settings))
    if place is None:
        return JSONResponse({"detail": "No city or town of this name in Germany, Austria or Switzerland.", "suggestions": suggestions}, status_code=404)
    head = {"city": place.name, "country": place.country, "stage": body.stage}
    now = time.monotonic()
    for key in [k for k, (at, _result) in _found.items() if now - at >= CACHE_SECONDS]:
        del _found[key]
    word = f"{quick.fold(place.name)}|{place.latitude}"
    if held := _found.get((word, body.stage)):
        return head | _shown(held[1], app_config) | {"mode": "live", "cached": True}
    # One request at a time, and nobody waits in line: waiting visitors would block the small server.
    if not _asking.acquire(blocking=False):
        return JSONResponse({"detail": BUSY}, status_code=429)
    try:
        # The second stage of a search that was just made does not wait for the pause.
        follow_up = body.stage == "wide" and (word, "near") in _found
        if not follow_up and time.monotonic() - _last_request < PAUSE_SECONDS:
            return JSONResponse({"detail": BUSY}, status_code=429)
        _last_request = time.monotonic()
        try:
            result = ask_now(place, body.stage, settings)
        except ValueError:
            copy = saved_copy(place, app_config, settings) if body.stage == "near" else None
            if copy is None:
                return JSONResponse({"detail": NO_ANSWER}, status_code=503)
            return head | _shown(copy, app_config) | {"mode": "saved", "cached": True}
        _found[(word, body.stage)] = (time.monotonic(), result)
        return head | _shown(result, app_config) | {"mode": "live", "cached": False}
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
