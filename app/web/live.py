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
from app.discovery.providers import wikidata_quick
from app.discovery.providers.overpass import parse_elements, parse_photon
from app.discovery.types import RawCandidate
from app.modules.creative.claims import claim_problems
from app.modules.creative.concept import brief_basis, template_angle
from app.modules.creative.config import load_creative_config, with_offer
from app.modules.outreach.public import public_drafts
from app.research.public_city import research_company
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
    angle: str = Field(default="", pattern=r"^[a-z0-9_]{0,80}$")  # empty: one that fits the persona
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
    angle = config.angle(body.angle) if body.angle else template_angle(config, body.persona)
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
        "facts": [{"title": f.title, "text": f.text} for f in facts], "story": angle.story, "cta": config.cta,
        "fiction": config.fiction_label if angle.fictional else "", "theme": angle.theme,
        "basis": brief_basis(config, angle, body.persona),
        "art": str(_art_templates().get_template("_art.html").module.art(angle.art)),
        # The Chat Story: the invented office chat, then the offer. Always labelled as invented, like the server's template.
        "chat": [{"who": line.who, "text": line.text} for line in angle.chat], "chat_title": config.chat_title,
        "chat_fiction": config.fiction_label, "seconds": config.video_seconds,
        "icons": [str(_art_templates().get_template("_brand.html").module.icon(key)) for key in angle.facts],
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


# ------------------------------------------------------------------ quick company search (OpenStreetMap)
# Deliberately small: two bounded map queries per city, one request to the public service at a time. No website is read
# and no model is asked. Answers are held in memory for ten minutes and never stored, as the privacy notice says.
ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter")
# The usage policy of the main instance rules out websites like the public demo. Private.coffee allows any project:
# the demo, on the server and in the visitor's browser, asks that one only.
# https://wiki.openstreetmap.org/wiki/Overpass_API (table "Instances with global data coverage")
DEMO_ENDPOINT = "https://overpass.private.coffee/api/interpreter"
# Wikimedia asks for a way to reach whoever runs the client: the address of the public site, never a person.
# https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy
AGENT = "LunchBenefitDemo/1.0 (https://lunchbenefit.pages.dev) httpx"
PHOTON_URL = "https://photon.komoot.io/reverse"
CACHE_SECONDS, PAUSE_SECONDS, ANSWER_BYTES = 600, 5, 900_000
# Photon answers with at most 50 places a request, so the wide search asks for a few kinds of business one by one.
PHOTON_QUERIES = {
    "near": (("office",),),
    "wide": (("office:company", "man_made:works"), ("office:it",),
             ("office:engineer", "office:consulting", "office:research", "office:lawyer", "office:tax_advisor", "office:accountant", "office:architect"),
             ("office:financial", "office:advertising_agency", "office:newspaper", "office:telecommunication", "office:logistics")),
}
OVERPASS_SECONDS, OVERPASS_SECONDS_WITH_SECOND, OVERPASS_REST_SECONDS = 14, 8, 600
_overpass_rests_until = 0.0
_wikidata_held: dict[str, tuple[float, list[RawCandidate]]] = {}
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
    cross_border: bool = False
    # The browser was just told by the map service that it is busy: the server does not ask the same service again.
    map_busy: bool = False


def _ask_service(method: str, url: str, settings: Settings, *, timeout: float = OVERPASS_SECONDS, **kwargs: Any) -> dict[str, Any]:
    """The JSON a public map service answers with, at most ANSWER_BYTES of it."""
    headers = {"User-Agent": AGENT, "Accept": "application/json"}
    with httpx.stream(method, url, timeout=timeout, headers=headers, **kwargs) as answer:
        answer.raise_for_status()
        body = bytearray()
        for chunk in answer.iter_bytes():
            body += chunk
            if len(body) > ANSWER_BYTES:
                raise ValueError("answer too large")
    return json.loads(bytes(body))


def _overpass(text: str, settings: Settings, timeout: float = OVERPASS_SECONDS) -> list[dict[str, Any]]:
    """The elements the public service answers with. Raises ValueError if no endpoint gives a usable answer."""
    for endpoint in ((DEMO_ENDPOINT,) if settings.app_env == "demo" else ENDPOINTS):
        try:
            answer = _ask_service("POST", endpoint, settings, timeout=timeout, data={"data": text})
            if not answer["elements"] and answer.get("remark"):
                raise ValueError(answer["remark"])  # a server that gave up answers with nothing and a remark
            return answer["elements"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logger.warning("Live search failed at %s: %s", endpoint.split("/")[2], exc)
    raise ValueError("no endpoint answered")


def _photon(place: quick.Place, stage: str, settings: Settings) -> list[RawCandidate]:
    """A second, independent search service over the same map data. Only coordinates, radius and kinds of entry are sent."""
    radius = quick.STAGES[stage][0]
    found: dict[tuple[str, int], dict[str, Any]] = {}
    for tags in PHOTON_QUERIES[stage]:
        params = [("lat", f"{place.latitude:.5f}"), ("lon", f"{place.longitude:.5f}"), ("radius", f"{radius:g}"), ("limit", "50"),
                  *[("osm_tag", tag) for tag in tags]]
        try:
            features = _ask_service("GET", PHOTON_URL, settings, timeout=8, params=params)["features"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            if not found:
                raise ValueError(str(exc)) from exc
            logger.warning("Photon stopped answering, the list is shorter: %s", exc)
            break
        for feature in features:
            properties = feature.get("properties") or {}
            found[(properties.get("osm_type"), properties.get("osm_id"))] = feature
    return parse_photon(list(found.values()))


def _wikidata(place: quick.Place, stage: str, settings: Settings) -> list[RawCandidate]:
    """The third source: fewer and mostly larger companies, always within the wider circle."""
    text = wikidata_quick.query(place.latitude, place.longitude, quick.STAGES["wide"][0])
    if (held := _wikidata_held.get(text)) and time.monotonic() - held[0] < CACHE_SECONDS:
        return held[1]  # both stages ask the same, and the service allows few requests
    try:
        answer = _ask_service("GET", wikidata_quick.ENDPOINT, settings, timeout=20, params={"query": text, "format": "json"})
        found = wikidata_quick.parse(answer["results"]["bindings"])
    except (httpx.HTTPError, KeyError) as exc:
        raise ValueError(str(exc)) from exc
    if len(_wikidata_held) > 50:
        _wikidata_held.clear()
    _wikidata_held[text] = (time.monotonic(), found)
    return found


# Further sources in the order they are tried: name shown, function, and the switch the public demo needs for it.
FALLBACKS = (("Photon (OpenStreetMap data)", "_photon", "DEMO_PHOTON_FALLBACK"), ("Wikidata", "_wikidata", "DEMO_WIKIDATA"))


def _further_sources(settings: Settings) -> list[tuple[str, str]]:
    """On this computer all of them. In the public demo only those its privacy notice names."""
    return [(name, function) for name, function, switch in FALLBACKS if settings.app_env != "demo" or os.environ.get(switch) == "1"]


def ranked(candidates: list[RawCandidate], place: quick.Place, radius: float, settings: Settings, cross_border: bool) -> dict[str, Any]:
    """The list of one answer, with what was left out and whether the source was cut off."""
    kept, abroad = quick.border_check(candidates, place, _places(settings), radius, cross_border=cross_border)
    companies, excluded = quick.rank(kept, place, load_discovery_config(settings), radius_km=radius)
    return {"companies": companies, "excluded": excluded, "abroad": abroad}


def ask_now(place: quick.Place, stage: str, settings: Settings, *, cross_border: bool = False, map_busy: bool = False) -> dict[str, Any]:
    """One live answer, ranked. Raises ValueError when no service answers."""
    global _overpass_rests_until
    provider, candidates, capped, further = "OpenStreetMap Overpass", None, False, _further_sources(settings)
    # A service that just failed is not waited for again by every visitor, as long as there is another source.
    if not further or (not map_busy and time.monotonic() >= _overpass_rests_until):
        try:
            elements = _overpass(quick.query(place, stage), settings, OVERPASS_SECONDS_WITH_SECOND if further else OVERPASS_SECONDS)
            candidates, capped = parse_elements(elements), len(elements) >= quick.STAGES[stage][1]
        except ValueError:
            if not further:
                raise
            _overpass_rests_until = time.monotonic() + OVERPASS_REST_SECONDS
    for name, function in further:
        if candidates is not None:
            break
        try:
            provider, candidates = name, globals()[function](place, stage, settings)
        except ValueError as exc:
            logger.warning("Live search failed at %s: %s", name, exc)
    if candidates is None:
        raise ValueError("no source answered")
    radius = quick.STAGES["wide" if provider == "Wikidata" else stage][0]
    # Wikidata states no position for a company, only that its headquarters is a place inside the circle.
    return {"provider": provider, "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"), "radius_km": radius,
            "capped": capped, **ranked(candidates, place, radius, settings, cross_border)}


def _places(settings: Settings) -> Path:
    return settings.resolved_config_dir / "places.json"


def saved_copy(place: quick.Place, settings: Settings) -> dict[str, Any] | None:
    """The dated copy of one search that ships with the configuration (scripts/refresh_map_snapshots.py)."""
    try:
        return json.loads((settings.resolved_config_dir / "map_snapshots" / f"{quick.slug(place.name)}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _shown(result: dict[str, Any], app_config: AppConfig) -> dict[str, Any]:
    """Reasons in words, in the language of the page. The held answer keeps codes."""
    german = i18n.language() == "de"
    industries = {x.key: x.label_de if german else x.label_en for x in app_config.industries.industries}
    words = {"legal_form": i18n._("Legal form in the name"), "website": i18n._("Website listed"), "works": i18n._("Production site on the map"),
             "branch": i18n._("Local agency or one of several branches"), "small_office": i18n._("Usually a small office"),
             "border:abroad": i18n._("Across the border"), "border:unsure": i18n._("Country not stated, may be across the border")}

    def reason(code: str) -> str:
        if code.startswith("industry:"):
            key = code.split(":", 1)[1]
            return industries.get(key) or key.replace("_", " ")
        if code.startswith("staff:"):
            return i18n._("{n} employees in the whole company (Wikidata)").format(n=code.split(":", 1)[1])
        if code.startswith("sites:"):
            return i18n._("{n} addresses listed").format(n=code.split(":", 1)[1])
        return words.get(code, code)

    return result | {"companies": [c | {"reasons": [reason(r) for r in c["reasons"]], "industry": next((reason(r) for r in c["reasons"] if r.startswith("industry:")), ""),
                                        # Research of one entry asks with the key, not with the words shown.
                                        "industry_key": next((r.split(":", 1)[1] for r in c["reasons"] if r.startswith("industry:")), "unknown")}
                                   for c in result["companies"]]}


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
    word = f"{quick.fold(place.name)}|{place.latitude}|{body.cross_border}"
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
            result = ask_now(place, body.stage, settings, cross_border=body.cross_border, map_busy=body.map_busy)
        except ValueError:
            copy = saved_copy(place, settings) if body.stage == "near" else None
            if copy is None:
                return JSONResponse({"detail": NO_ANSWER}, status_code=503)
            return head | _shown(copy, app_config) | {"mode": "saved", "cached": True}
        _found[(word, body.stage)] = (time.monotonic(), result)
        return head | _shown(result, app_config) | {"mode": "live", "cached": False}
    finally:
        _asking.release()


# ------------------------------------------------------------------ the same search, asked by the visitor's browser
# The map services refuse the host of the public demo, not its visitors. Off until the privacy notice says so.
def browser_map_on(settings: Settings) -> bool:
    return settings.app_env == "demo" and os.environ.get("DEMO_BROWSER_MAP") == "1"


class BrowserPlace(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: Literal["node", "way", "relation"]
    id: int = Field(ge=1, le=10**13)
    name: str = Field(min_length=1, max_length=120)
    key: Literal["office", "man_made"] = "office"
    value: str = Field(default="yes", max_length=40, pattern=r"^[a-z0-9_;:-]*$")
    lat: float = Field(ge=45, le=56)
    lon: float = Field(ge=5, le=18)
    street: str = Field(default="", max_length=80)
    housenumber: str = Field(default="", max_length=12)
    postcode: str = Field(default="", max_length=10)
    website: str = Field(default="", max_length=200)
    country: str = Field(default="", max_length=2, pattern=r"^[A-Za-z]*$")


class BrowserResults(SearchRequest):
    source: Literal["overpass", "photon"]
    places: list[BrowserPlace] = Field(max_length=800)
    capped: bool = False


def _browser_only(settings: Settings) -> None:
    if not browser_map_on(settings):
        raise NotFoundError("This function is switched off")


@search_router.post("/discovery-live-plan")
def discovery_live_plan(body: SearchRequest, settings: AppSettings) -> Any:
    """What the browser has to ask the map service for a typed town: coordinates, radius and kinds of entry."""
    _browser_only(settings)
    place, suggestions = quick.find_place(body.city, _places(settings))
    if place is None:
        return JSONResponse({"detail": "No city or town of this name in Germany, Austria or Switzerland.", "suggestions": suggestions}, status_code=404)
    radius = quick.STAGES[body.stage][0]
    return {"city": place.name, "overpass": {"url": DEMO_ENDPOINT, "query": quick.query(place, body.stage), "limit": quick.STAGES[body.stage][1]},
            "photon": {"url": PHOTON_URL, "queries": [[["lat", f"{place.latitude:.5f}"], ["lon", f"{place.longitude:.5f}"], ["radius", f"{radius:g}"],
                                                       ["limit", "50"], *[["osm_tag", tag] for tag in tags]] for tags in PHOTON_QUERIES[body.stage]]}}


@search_router.post("/discovery-live-rank")
def discovery_live_rank(body: BrowserResults, settings: AppSettings, app_config: Config) -> Any:
    """Ranks what the browser got. It is the visitor's own input: checked, shown to them only, never kept."""
    _browser_only(settings)
    place, _suggestions = quick.find_place(body.city, _places(settings))
    if place is None:
        raise NotFoundError("No city or town of this name")
    radius = quick.STAGES[body.stage][0]
    elements = []
    for entry in body.places:
        tags = {"addr:country": entry.country.upper(), "name": entry.name, entry.key: entry.value or "yes", "addr:street": entry.street, "addr:housenumber": entry.housenumber,
                "addr:postcode": entry.postcode, "website": entry.website}
        elements.append({"type": entry.type, "id": entry.id, "lat": entry.lat, "lon": entry.lon, "center": {"lat": entry.lat, "lon": entry.lon},
                         "tags": {k: v for k, v in tags.items() if v}})
    service = "Overpass (Private.coffee)" if body.source == "overpass" else "Photon (komoot)"
    result = {"provider": f"OpenStreetMap {service}, {i18n._('asked by your browser')}", "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
              "radius_km": radius, "capped": body.capped, **ranked(parse_elements(elements), place, radius, settings, body.cross_border)}
    return {"city": place.name, "country": place.country, "stage": body.stage} | _shown(result, app_config) | {"mode": "live", "cached": False}


# ------------------------------------------------------------------ research of one company of the list
# Reads a company website on the server and may ask the AI gateway. Off until the privacy notice says so.
RESEARCH_PER_HOUR, RESEARCH_PER_DAY = 5, 40  # per visitor and for everybody; the gateway has its own, persistent budget
_researched: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_research_hits: dict[str, list[float]] = {}
_researching = threading.Lock()
RESEARCH_BUSY = "Another company is being researched. Try again in half a minute."
RESEARCH_LIMIT = "The research limit of the public demo is reached. Try again later."


def city_research_on(settings: Settings) -> bool:
    return settings.app_env == "demo" and os.environ.get("DEMO_CITY_RESEARCH") == "1"


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str = Field(min_length=2, max_length=60)
    name: str = Field(min_length=2, max_length=120)
    website: str = Field(min_length=4, max_length=200)
    industry: str = Field(default="unknown", max_length=60, pattern=r"^[a-z0-9_]*$")


def _over_limit(client: str, now: float) -> bool:
    for key in [k for k, hits in _research_hits.items() if not hits or now - hits[-1] > 86_400]:
        del _research_hits[key]
    own = [t for t in _research_hits.get(client, []) if now - t < 3600]
    everybody = [t for t in _research_hits.get("", []) if now - t < 86_400]
    if len(own) >= RESEARCH_PER_HOUR or len(everybody) >= RESEARCH_PER_DAY:
        return True
    _research_hits[client], _research_hits[""] = [*own, now], [*everybody, now]
    return False


def _left(client: str, now: float) -> int:
    """How many more companies this visitor may have read in this hour."""
    own = sum(now - t < 3600 for t in _research_hits.get(client, []))
    everybody = sum(now - t < 86_400 for t in _research_hits.get("", []))
    return max(0, min(RESEARCH_PER_HOUR - own, RESEARCH_PER_DAY - everybody))


@router.post("/city-research-live")
def city_research(body: ResearchRequest, request: Request, settings: AppSettings, app_config: Config) -> Any:
    """The facts and points of one company of a live list. Read now, held ten minutes in memory, never stored."""
    if not city_research_on(settings):
        raise NotFoundError("This function is switched off")
    place, _suggestions = quick.find_place(body.city, _places(settings))
    if place is None:
        raise NotFoundError("No city or town of this name")
    website = body.website if "://" in body.website else f"https://{body.website}"
    if not website.lower().startswith(("https://", "http://")):
        return JSONResponse({"detail": "This entry has no website that can be read."}, status_code=422)
    now = time.monotonic()
    for key in [k for k, (at, _result) in _researched.items() if now - at >= CACHE_SECONDS]:
        del _researched[key]
    language = i18n.language()
    held_as = (website, quick.fold(f"{body.name}|{place.name}|{body.industry}|{language}"))
    client = request.headers.get("x-demo-client") or request.headers.get("cf-connecting-ip") or "unknown"
    if held := _researched.get(held_as):
        return held[1] | {"left": _left(client, now)}
    if not _researching.acquire(blocking=False):
        return JSONResponse({"detail": RESEARCH_BUSY}, status_code=429)
    try:
        if _over_limit(client, now):
            return JSONResponse({"detail": RESEARCH_LIMIT}, status_code=429)
        result = research_company(
            name=body.name, website=website, city=place.name, country=place.country, industry=body.industry or "unknown",
            minimum=app_config.campaign_defaults.min_employees, settings=settings,
            drafter=lambda found: public_drafts(name=body.name, website=website, city=place.name, found=found, app_config=app_config, settings=settings, language=language))
        if result["pages"]:
            _researched[held_as] = (time.monotonic(), result)
        return result | {"left": _left(client, now)}
    finally:
        _researching.release()


class SentenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=600)
    language: Literal["de", "en"]


@router.post("/voice-sounds")
def voice_sounds(body: SentenceRequest) -> dict[str, Any]:
    """The sound codes of one sentence of the agent. Nothing is stored."""
    return voices.sounds(body.text, body.language)
