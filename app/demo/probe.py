"""Temporary check from the hosting server: which map sources answer it. Remove after use.

Fixed cities, no visitor input, nothing stored. Returns status code, number of entries and milliseconds only.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

PATH = "/_probe/7dnxq1kumefhe"
EVERY_SECONDS = 600
CITIES = {"Ingolstadt": (48.76302, 11.42504), "Heidelberg": (49.40936, 8.69472), "Konstanz": (47.66000, 9.17580)}
AGENT = "CompanyResearchBot/0.3 (public company pages; respects robots.txt)"
PLAIN_AGENT = "OfficeMapDemo/1.0"
_last: tuple[float, dict[str, Any]] | None = None


def _overpass(url: str, agent: str, lat: float, lon: float) -> httpx.Response:
    query = f'[out:json][timeout:10];nwr(around:1500,{lat},{lon})["office"]["name"];out center tags 60;'
    return httpx.post(url, data={"data": query}, headers={"User-Agent": agent}, timeout=15)


def _photon(lat: float, lon: float) -> httpx.Response:
    params = {"lat": lat, "lon": lon, "radius": 5, "limit": 50, "osm_tag": "office"}
    return httpx.get("https://photon.komoot.io/reverse", params=params, headers={"User-Agent": AGENT}, timeout=15)


def _wikidata(lat: float, lon: float) -> httpx.Response:
    query = ('SELECT ?item WHERE { SERVICE wikibase:around { ?item wdt:P625 ?c . bd:serviceParam wikibase:center '
             f'"Point({lon} {lat})"^^geo:wktLiteral ; wikibase:radius "8" . }} ?item wdt:P856 ?web . }} LIMIT 200')
    return httpx.get("https://query.wikidata.org/sparql", params={"query": query, "format": "json"}, headers={"User-Agent": AGENT}, timeout=20)


SOURCES = {
    "overpass-api.de": (lambda a, o: _overpass("https://overpass-api.de/api/interpreter", AGENT, a, o), "elements"),
    "overpass-api.de plain agent": (lambda a, o: _overpass("https://overpass-api.de/api/interpreter", PLAIN_AGENT, a, o), "elements"),
    "overpass.private.coffee": (lambda a, o: _overpass("https://overpass.private.coffee/api/interpreter", AGENT, a, o), "elements"),
    "photon.komoot.io": (_photon, "features"),
    "query.wikidata.org": (_wikidata, "bindings"),
}


def _one(source: str, city: str) -> dict[str, Any]:
    ask, key = SOURCES[source]
    started = time.monotonic()
    status, count = None, None
    try:
        answer = ask(*CITIES[city])
        status = answer.status_code
        if status == 200:
            body = answer.json()
            count = len(body["results"][key] if key == "bindings" else body[key])
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        status = status or type(exc).__name__
    return {"city": city, "status": status, "count": count, "ms": round(1000 * (time.monotonic() - started))}


def _source(source: str) -> list[dict[str, Any]]:
    found = []
    for city in CITIES:
        found.append(_one(source, city))
        time.sleep(1.5)
    return found


def run() -> dict[str, Any]:
    """One round at most every EVERY_SECONDS; in between the last answer."""
    global _last
    if _last and time.monotonic() - _last[0] < EVERY_SECONDS:
        return _last[1] | {"cached": True}
    _last = (time.monotonic(), {"running": True})
    with ThreadPoolExecutor(len(SOURCES)) as pool:
        results = dict(zip(SOURCES, pool.map(_source, SOURCES)))
    _last = (time.monotonic(), {"results": results})
    return _last[1] | {"cached": False}
