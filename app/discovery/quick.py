"""Quick discovery: a typed city name to a preliminary, rule-based list of companies from the map, in seconds.

Nothing here reads websites or asks a model. A name is resolved with config/places.json on this server, so the public
map service receives only coordinates and a radius. The preliminary score is the relevance rule of the discovery
engine, applied to what the map states; what the map does not state stays unknown. It is not an ICP score.
"""

from __future__ import annotations

import difflib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.discovery.classify import classify, published_legal_form
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import distance_from_center
from app.discovery.matching import NameIndex
from app.discovery.normalize import canonical_domain, normalize_name
from app.discovery.types import RawCandidate

# stage -> (radius in km, most map entries read)
STAGES = {"near": (1.5, 80), "wide": (5.0, 800)}
# A local agency or one branch of many is a few desks, not the employer: it stays listed, further down.
BRANCH_PENALTY = 25
# Offices that are usually a handful of desks when no company form says otherwise, and brokers whatever the form.
SMALL_OFFICE_PENALTY = 15
_SMALL_OFFICES = {"lawyer", "tax_advisor", "accountant", "notary", "architect", "surveyor", "insurance", "financial_advisor", "advertising_agency"}
_BROKER = re.compile(r"makler|maklerei|finanzberatung|vermoegensberatung")
# Employees a register states for the whole company, never for one site: (at least, points).
STAFF_POINTS = ((250, 20), (50, 10))
# A town of another country this far beyond the search circle makes the side of the border a question.
BORDER_KM = 3.0
_POSTCODE_DIGITS = {"DE": 5, "AT": 4, "CH": 4}
_COUNTRY_DOMAIN = {"de": "DE", "at": "AT", "ch": "CH", "li": "LI", "fr": "FR"}
_AGENCY_OFFICES = {"insurance", "financial", "financial_advisor"}
_AGENCY_SITE = re.compile(r"^https?://(?:vertretung|vertretungen|agentur|agenturen|berater)\.|/(?:vertretung|vertretungen|agentur|berater|filiale|filialen|standorte?|geschaeftsstelle)/", re.IGNORECASE)


@dataclass(frozen=True)
class Place:
    name: str
    latitude: float
    longitude: float
    population: int
    country: str
    aliases: tuple[str, ...] = ()


def fold(text: str) -> str:
    """For comparing names: "Würzburg", "wuerzburg" and "WÜRZBURG" are the same."""
    text = text.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", text))


@lru_cache(maxsize=2)
def _index(file: str) -> dict[str, list[Place]]:
    found: dict[str, list[Place]] = {}
    for name, latitude, longitude, population, country, aliases in json.loads(Path(file).read_text(encoding="utf-8")):
        place = Place(name, latitude, longitude, population, country, tuple(aliases))
        for word in {fold(n) for n in (name, *aliases)}:
            found.setdefault(word, []).append(place)
    for places in found.values():
        places.sort(key=lambda p: -p.population)
    return found


def find_place(typed: str, file: Path) -> tuple[Place | None, list[str]]:
    """The town of this name, the largest if there are several. Without one, names that come close."""
    index, word = _index(str(file)), fold(typed)
    if not word:
        return None, []
    exact = index.get(word, [])
    if own := [p for p in exact if fold(p.name) == word]:
        return own[0], []
    # "Freiburg" is Freiburg im Breisgau before the Swiss Fribourg that is also called so: the largest wins.
    longer = [p for key, places in index.items() if key.startswith(word + " ") for p in places]
    if exact or longer:
        return max([*exact, *longer], key=lambda p: p.population), []
    close = difflib.get_close_matches(word, index.keys(), n=3, cutoff=0.75)
    return None, [index[c][0].name for c in close]


def query(place: Place, stage: str) -> str:
    """A square around the centre: the map service answers a box far faster than a circle. rank() cuts the corners off."""
    radius, limit = STAGES[stage]
    north = radius / 111.2
    east = north / math.cos(math.radians(place.latitude))
    box = f"{place.latitude - north:.5f},{place.longitude - east:.5f},{place.latitude + north:.5f},{place.longitude + east:.5f}"
    body = 'nwr["office"]["name"];'
    if stage == "wide":
        body = f'({body}nwr["man_made"="works"]["name"];);'
    return f"[out:json][timeout:20][maxsize:67108864][bbox:{box}];{body}out center tags {limit};"


def _km(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    return math.hypot(a_lat - b_lat, (a_lon - b_lon) * math.cos(math.radians(a_lat))) * 111.2


def _country_side(found: RawCandidate, home: str, foreign: list[Place], own: list[Place]) -> str:
    """"home", "abroad" or "unsure", from what the entry states. Never from the name."""
    stated = (found.country or found.tags.get("addr:country") or "").upper()
    if stated:
        return "home" if stated == home else "abroad"
    if not foreign:
        return "home"  # far from every border the position on the map settles it
    postcode = re.sub(r"^(?:D|A|CH)-", "", (found.postcode or "").strip())
    if postcode.isdigit():
        if len(postcode) != _POSTCODE_DIGITS[home]:
            return "abroad"
        if home == "DE":
            return "home"
    domain = canonical_domain(found.website) or ""
    if hint := _COUNTRY_DOMAIN.get(domain.rsplit(".", 1)[-1]):
        return "home" if hint == home else "abroad"
    if found.lat is None or found.lon is None:
        return "unsure"
    nearest = min(foreign + own, key=lambda p: _km(found.lat, found.lon, p.latitude, p.longitude))
    return "unsure" if nearest.country != home else "home"


def border_check(candidates: list[RawCandidate], place: Place, places: Path, radius_km: float,
                 *, cross_border: bool = False) -> tuple[list[RawCandidate], int]:
    """(entries to rank, number left out because they state another country). Unclear ones stay and are marked."""
    near = {p for found in _index(str(places)).values() for p in found
            if _km(place.latitude, place.longitude, p.latitude, p.longitude) <= radius_km + BORDER_KM}
    foreign = [p for p in near if p.country != place.country]
    own = [p for p in near if p.country == place.country] + [place]
    kept, abroad = [], 0
    for found in candidates:
        side = _country_side(found, place.country, foreign, own)
        if side == "abroad" and not cross_border:
            abroad += 1
            continue
        if side != "home":
            found.extra["border"] = side
        kept.append(found)
    return kept, abroad


def _is_branch(found: RawCandidate, cfg: DiscoveryConfig, *, repeated: bool) -> bool:
    if repeated:
        return True
    if found.website and _AGENCY_SITE.search(found.website):
        return True
    if found.tags.get("office") not in _AGENCY_OFFICES:
        return False
    return published_legal_form(found, cfg) is None or NameIndex(found.name).first_match(cfg.small_practice_hints) is not None


def slug(name: str) -> str:
    """File name of the saved copy of one town."""
    return fold(name).replace(" ", "-")


def company_key(name: str, cfg: DiscoveryConfig) -> str:
    """One company however it is written: without legal form, spaces, dots or umlaut spelling."""
    return normalize_name(fold(name), cfg.legal_suffixes).replace(" ", "")


def rank(candidates: list[RawCandidate], place: Place, cfg: DiscoveryConfig, *, radius_km: float | None = None) -> tuple[list[dict[str, Any]], int]:
    """(one row per company, best first; number of entries the exclusion rules removed).

    Reasons are codes, worded by the caller. Entries outside `radius_km` are left out."""
    rows: dict[str, dict[str, Any]] = {}
    addresses: dict[str, set[str]] = {}
    excluded = 0
    for found in candidates:
        distance = None
        if found.lat is not None and found.lon is not None:
            # None outside the region the distance rule trusts; the entry stays, without a distance.
            km = distance_from_center(found.lat, found.lon, place.latitude, place.longitude)
            if km is not None and radius_km is not None and km > radius_km:
                continue
            distance = None if km is None else round(km, 1)
        result = classify(found, cfg)
        if result.excluded:
            excluded += 1
            continue
        key = company_key(found.name, cfg)
        address = ", ".join(p for p in (" ".join(filter(None, (found.street, found.housenumber))), found.postcode) if p)
        if address:
            addresses.setdefault(key, set()).add(fold(address))
        reasons = []
        if result.industry != "unknown":
            reasons.append(f"industry:{result.industry}")
        legal = "corporate legal form" in result.signals
        if legal:
            reasons.append("legal_form")
        if found.website:
            reasons.append("website")
        if found.place_type in ("works", "industrial_site"):
            reasons.append("works")
        score = result.relevance
        office = found.tags.get("office")
        if _BROKER.search(fold(found.name)) or (office in _SMALL_OFFICES and not legal):
            reasons.append("small_office")
            score -= SMALL_OFFICE_PENALTY
        if _is_branch(found, cfg, repeated=False):
            reasons.append("branch")
            score -= BRANCH_PENALTY
        if found.employees:
            reasons.append(f"staff:{found.employees}")
            score += next((points for least, points in STAFF_POINTS if found.employees >= least), 0)
        if border := found.extra.get("border"):
            reasons.append(f"border:{border}")
            score -= 20
        row = {
            "key": key, "name": found.name, "kind": office or found.tags.get("man_made", ""), "industry": result.industry, "address": address,
            "website": found.website, "source": found.source_url, "distance_km": distance,
            "score": max(0, min(100, score)), "reasons": reasons,
        }
        held = rows.get(key)
        if held is None:
            rows[key] = row
            continue
        # The same company again: the better entry stays and takes over what only the other one states.
        best, other = (row, held) if (row["score"], bool(row["address"])) > (held["score"], bool(held["address"])) else (held, row)
        for field in ("address", "website", "distance_km"):
            if best[field] in (None, ""):
                best[field] = other[field]
        rows[key] = best
    for key, row in rows.items():
        if len(addresses.get(key, ())) > 1:
            row["reasons"] = [*row["reasons"], f"sites:{len(addresses[key])}"]
    return sorted(rows.values(), key=lambda r: (-r["score"], r["distance_km"] if r["distance_km"] is not None else 99.0, r["name"])), excluded
