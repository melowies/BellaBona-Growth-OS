"""Geographical engine: distances, radius checks and city resolution.

City resolution order (no code edit needed to add a city):
  1. config/cities.yaml,
  2. cities previously added through the application (``search_cities`` table),
  3. OpenStreetMap Nominatim (German places only, cached, rate limited), stored for reuse.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config_loader import AppConfig
from app.core.errors import GrowthOSError
from app.db.models.discovery import SearchCity
from app.discovery.http import FetchError, PoliteHttp
from app.discovery.normalize import fold_german, normalize_city, slugify_city

EARTH_RADIUS_KM = 6371.0088
# Rough bounding box of Germany; coordinates outside it are not treated as reliable for German searches.
GERMANY_BBOX = (47.2, 55.1, 5.8, 15.1)
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"


class CityNotFoundError(GrowthOSError):
    code = "city_not_found"
    http_status = 404


@dataclass(frozen=True)
class ResolvedCity:
    key: str
    name: str
    country: str
    country_code: str
    latitude: float
    longitude: float
    default_radius_km: int
    source: str  # "config" | "custom" | "nominatim"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def within_radius(lat: float, lon: float, center_lat: float, center_lon: float, radius_km: float) -> bool:
    return haversine_km(lat, lon, center_lat, center_lon) <= radius_km


def is_reliable_coordinate(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    try:
        lat_f, lon_f = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if math.isnan(lat_f) or math.isnan(lon_f) or (lat_f == 0 and lon_f == 0):
        return False
    s, n, w, e = GERMANY_BBOX
    return s <= lat_f <= n and w <= lon_f <= e


def distance_from_center(lat: float | None, lon: float | None, center_lat: float, center_lon: float) -> float | None:
    if not is_reliable_coordinate(lat, lon):
        return None
    return round(haversine_km(float(lat), float(lon), center_lat, center_lon), 2)


class CityResolver:
    def __init__(self, session: Session, config: AppConfig, http: PoliteHttp | None = None) -> None:
        self._session = session
        self._config = config
        self._http = http

    # Listing --------------------------------------------------------------------------
    def list_cities(self) -> list[ResolvedCity]:
        cities = [self._from_config(c) for c in self._config.cities.cities]
        known = {c.key for c in cities}
        for row in self._session.scalars(select(SearchCity).order_by(SearchCity.name)):
            if row.key not in known:
                cities.append(self._from_row(row))
        return cities

    # Resolution -----------------------------------------------------------------------
    def get(self, key_or_name: str, *, allow_lookup: bool = True) -> ResolvedCity:
        text = (key_or_name or "").strip()
        if not text:
            raise CityNotFoundError("City name is required")
        wanted = normalize_city(text)
        slug = slugify_city(text)
        for city in self.list_cities():
            if city.key == text.lower() or city.key == slug or normalize_city(city.name) == wanted:
                return city
        if not allow_lookup:
            raise CityNotFoundError(f"Unknown city '{text}'")
        return self._lookup_and_store(text)

    def _lookup_and_store(self, name: str) -> ResolvedCity:
        if self._http is None:
            raise CityNotFoundError(f"City '{name}' is not configured and online lookup is unavailable")
        try:
            result = self._http.get(
                NOMINATIM_URL,
                provider="nominatim",
                params={
                    "q": name, "countrycodes": "de", "format": "jsonv2", "limit": "5",
                    "addressdetails": "1", "accept-language": "de",
                },
                min_interval=1.1,
                ttl_hours=24 * 90,
            )
            payload = _json_list(result.text)
        except FetchError as exc:
            raise CityNotFoundError(f"Could not look up '{name}': {exc}") from exc
        place = _pick_place(payload)
        if place is None:
            raise CityNotFoundError(f"No German city named '{name}' was found")
        address = place.get("address") or {}
        display = (
            address.get("city") or address.get("town") or address.get("municipality")
            or address.get("village") or place.get("name") or name
        )
        key = slugify_city(display)
        existing = self._session.scalar(select(SearchCity).where(SearchCity.key == key))
        if existing is None:
            existing = SearchCity(
                key=key, name=display, country="Germany", country_code="DE",
                latitude=float(place["lat"]), longitude=float(place["lon"]), default_radius_km=25,
                source_url=f"https://www.openstreetmap.org/{place.get('osm_type', 'relation')}/{place.get('osm_id', '')}",
            )
            self._session.add(existing)
            self._session.flush()
        return self._from_row(existing)

    @staticmethod
    def _from_config(c) -> ResolvedCity:
        return ResolvedCity(
            key=c.key, name=c.name, country=c.country, country_code=c.country_code,
            latitude=c.latitude, longitude=c.longitude, default_radius_km=c.search_radius_km, source="config",
        )

    @staticmethod
    def _from_row(row: SearchCity) -> ResolvedCity:
        return ResolvedCity(
            key=row.key, name=row.name, country=row.country, country_code=row.country_code,
            latitude=row.latitude, longitude=row.longitude, default_radius_km=row.default_radius_km,
            source="custom",
        )


def _json_list(text: str) -> list[dict]:
    import json

    data = json.loads(text)
    return data if isinstance(data, list) else []


def _pick_place(results: list[dict]) -> dict | None:
    preferred = {"city", "town", "municipality", "village", "borough", "suburb", "city_district"}
    for item in results:
        if item.get("addresstype") in preferred or item.get("type") in {"city", "town", "administrative", "village"}:
            if item.get("lat") and item.get("lon"):
                return item
    return next((r for r in results if r.get("lat") and r.get("lon")), None)


def display_city_name(value: str | None) -> str:
    return (value or "").strip() or fold_german(value)
