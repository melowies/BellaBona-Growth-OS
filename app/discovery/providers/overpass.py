"""OpenStreetMap discovery through the public Overpass API (ODbL data)."""

from __future__ import annotations

import json

from app.discovery.http import FetchError
from app.discovery.normalize import normalize_website
from app.discovery.providers.base import ProviderContext
from app.discovery.types import ProviderResult, ProviderUnavailable, RawCandidate

SOURCE_KEY = "overpass"
PHOTON_LIMIT = 50

QUERY_TEMPLATE = """[out:json][timeout:{timeout}];
(
  nwr(around:{radius_m},{lat},{lon})["office"]["name"];
  nwr(around:{radius_m},{lat},{lon})["man_made"="works"]["name"];
  nwr(around:{radius_m},{lat},{lon})["industrial"]["name"];
  nwr(around:{radius_m},{lat},{lon})["landuse"~"^(industrial|commercial)$"]["name"];
  nwr(around:{radius_m},{lat},{lon})["building"~"^(industrial|office|commercial)$"]["name"];
);
out center tags;"""


def build_query(lat: float, lon: float, radius_km: float, timeout: int = 120) -> str:
    return QUERY_TEMPLATE.format(timeout=timeout, radius_m=int(radius_km * 1000), lat=f"{lat:.5f}", lon=f"{lon:.5f}")


def _place_type(tags: dict[str, str]) -> str:
    if tags.get("man_made") == "works":
        return "works"
    if tags.get("industrial") or tags.get("landuse") in {"industrial", "commercial"}:
        return "industrial_site"
    if tags.get("office"):
        return "office"
    if tags.get("building"):
        return "building"
    return "company"


def parse_elements(elements: list[dict]) -> list[RawCandidate]:
    out: list[RawCandidate] = []
    for el in elements:
        tags: dict[str, str] = el.get("tags") or {}
        name = (tags.get("name") or "").strip()
        if not name:
            continue
        etype, eid = el.get("type", "node"), el.get("id")
        if etype == "node":
            lat, lon = el.get("lat"), el.get("lon")
        else:
            center = el.get("center") or {}
            lat, lon = center.get("lat"), center.get("lon")
        website = normalize_website(tags.get("website") or tags.get("contact:website") or tags.get("url"))
        url = f"https://www.openstreetmap.org/{etype}/{eid}"
        kind = next((f"{k}={tags[k]}" for k in ("office", "man_made", "industrial", "landuse", "building") if k in tags), "")
        addr = ", ".join(
            p for p in [
                " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x),
                " ".join(x for x in (tags.get("addr:postcode"), tags.get("addr:city")) if x),
            ] if p
        )
        out.append(
            RawCandidate(
                source=SOURCE_KEY,
                source_id=f"{etype}/{eid}",
                source_url=url,
                name=name,
                legal_name=tags.get("official_name") or None,
                website=website,
                street=tags.get("addr:street"),
                housenumber=tags.get("addr:housenumber"),
                postcode=tags.get("addr:postcode"),
                city=tags.get("addr:city"),
                country=tags.get("addr:country"),
                lat=float(lat) if lat is not None else None,
                lon=float(lon) if lon is not None else None,
                tags=tags,
                place_type=_place_type(tags),
                excerpt=f"OpenStreetMap {etype}/{eid}: name '{name}'" + (f", {kind}" if kind else "") + (f", address {addr}" if addr else ""),
                verification="inferred",
                extraction="directory_public",
            )
        )
    return out


def parse_photon(features: list[dict]) -> list[RawCandidate]:
    """Features of Photon, a second search service over OpenStreetMap data, in the same shape as Overpass elements."""
    elements = []
    for feature in features:
        props = feature.get("properties") or {}
        point = (feature.get("geometry") or {}).get("coordinates") or [None, None]
        tags = {"name": props.get("name") or "", props.get("osm_key") or "office": props.get("osm_value") or "yes",
                "addr:street": props.get("street"), "addr:housenumber": props.get("housenumber"),
                "addr:postcode": props.get("postcode"), "addr:city": props.get("city"), "addr:country": props.get("countrycode")}
        kind = {"N": "node", "W": "way", "R": "relation"}.get(props.get("osm_type"), "node")
        elements.append({"type": kind, "id": props.get("osm_id"), "lat": point[1], "lon": point[0],
                         "center": {"lat": point[1], "lon": point[0]}, "tags": {k: v for k, v in tags.items() if v}})
    return parse_elements(elements)


class OverpassProvider:
    key = SOURCE_KEY
    label = "OpenStreetMap (Overpass)"

    def discover(self, ctx: ProviderContext) -> ProviderResult:
        ctx.checkpoint()
        query = build_query(ctx.center_lat, ctx.center_lon, ctx.radius_km, int(ctx.settings.timeout_seconds))
        endpoints = ctx.settings.endpoints or ["https://overpass-api.de/api/interpreter"]
        stats = ctx.http.stats_for(self.key)
        last_error = "no endpoint reachable"
        for endpoint in endpoints:
            ctx.emit(f"Querying OpenStreetMap Overpass ({endpoint.split('/')[2]})", endpoint=endpoint)
            try:
                result = ctx.http.post(
                    endpoint,
                    provider=self.key,
                    data={"data": query},
                    headers={"Accept": "application/json"},
                    min_interval=ctx.settings.min_interval_seconds,
                    timeout=ctx.settings.timeout_seconds + 15,
                    max_retries=2,
                )
                payload = json.loads(result.text)
            except FetchError as exc:
                last_error = f"{endpoint.split('/')[2]}: {exc}"
                ctx.emit(f"Overpass endpoint failed: {last_error}", level="warning")
                continue
            except json.JSONDecodeError:
                last_error = f"{endpoint.split('/')[2]}: invalid JSON"
                ctx.emit(f"Overpass endpoint returned invalid data: {last_error}", level="warning")
                continue
            elements = payload.get("elements", [])
            remark = payload.get("remark")
            candidates = parse_elements(elements)
            notes = [f"{len(elements)} OSM elements, {len(candidates)} named"]
            if result.from_cache and result.fetched_at:
                notes.append(f"Saved answer from {result.fetched_at:%Y-%m-%d %H:%M} UTC, not asked again")
                ctx.emit(f"Using the saved OpenStreetMap answer from {result.fetched_at:%Y-%m-%d %H:%M} UTC (not live)")
            if remark:
                notes.append(f"Overpass remark: {remark}")
            return ProviderResult(
                provider=self.key, candidates=candidates, requests=stats.requests,
                failed_requests=stats.failures, cache_hits=stats.cache_hits, notes=notes,
            )
        return self._fallback(ctx, query, endpoints, last_error)

    def _fallback(self, ctx: ProviderContext, query: str, endpoints: list[str], error: str) -> ProviderResult:
        """When no endpoint answers: the last stored answer for this search, then a second service. Both are marked partial."""
        stats = ctx.http.stats_for(self.key)
        for endpoint in endpoints:
            old = ctx.http.saved("POST", endpoint, data={"data": query})
            if old is None:
                continue
            try:
                candidates = parse_elements(json.loads(old.text).get("elements", []))
            except json.JSONDecodeError:
                continue
            note = f"CACHED, not live: all map endpoints failed ({error}); using the answer saved on {old.fetched_at:%Y-%m-%d %H:%M} UTC"
            ctx.emit(note, level="warning")
            return ProviderResult(provider=self.key, candidates=candidates, requests=stats.requests,
                                  failed_requests=stats.failures, cache_hits=stats.cache_hits, notes=[note], partial=True)
        if ctx.settings.photon_url:
            ctx.emit("Asking the second map service (Photon)", level="warning")
            try:
                result = ctx.http.get(
                    ctx.settings.photon_url, provider=self.key, max_retries=1, timeout=20, cache=False,
                    params={"lat": f"{ctx.center_lat:.5f}", "lon": f"{ctx.center_lon:.5f}", "osm_tag": "office",
                            "radius": f"{ctx.radius_km:g}", "limit": str(PHOTON_LIMIT)})
                candidates = parse_photon(json.loads(result.text).get("features", []))
            except (FetchError, json.JSONDecodeError) as exc:
                error = f"{error}; Photon failed: {exc}"
            else:
                note = f"Overpass failed ({error}); {len(candidates)} offices from the second service Photon, at most {PHOTON_LIMIT}: incomplete"
                ctx.emit(note, level="warning")
                return ProviderResult(provider=self.key, candidates=candidates, requests=stats.requests,
                                      failed_requests=stats.failures, cache_hits=stats.cache_hits, notes=[note], partial=True)
        raise ProviderUnavailable(error)
