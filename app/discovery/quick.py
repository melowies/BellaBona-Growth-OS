"""Quick discovery: a typed city name to a preliminary, rule-based list of companies from the map, in seconds.

Nothing here reads websites or asks a model. A name is resolved with config/places.json on this server, so the public
map service receives only coordinates and a radius. The preliminary score is the relevance rule of the discovery
engine, applied to what the map states; what the map does not state stays unknown. It is not an ICP score.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.discovery.classify import classify, published_legal_form
from app.discovery.config import DiscoveryConfig
from app.discovery.geo import distance_from_center
from app.discovery.matching import NameIndex
from app.discovery.types import RawCandidate

# stage -> (radius in km, most map entries read)
STAGES = {"near": (1.5, 60), "wide": (5.0, 300)}
# A local agency or one branch of many is a few desks, not the employer: it stays listed, further down.
BRANCH_PENALTY = 25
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
    radius, limit = STAGES[stage]
    around = f"(around:{int(radius * 1000)},{place.latitude:.5f},{place.longitude:.5f})"
    body = f'nwr{around}["office"]["name"];'
    if stage == "wide":
        body = f'({body}nwr{around}["man_made"="works"]["name"];);'
    return f"[out:json][timeout:15];{body}out center tags {limit};"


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


def rank(candidates: list[RawCandidate], place: Place, cfg: DiscoveryConfig) -> tuple[list[dict[str, Any]], int]:
    """(rows best first, number of entries the exclusion rules removed). Reasons are codes, worded by the caller."""
    rows, excluded, seen = [], 0, set()
    names = Counter(fold(c.name) for c in {(fold(c.name), c.street or ""): c for c in candidates}.values())
    for found in candidates:
        key = (fold(found.name), found.street or "")
        if key in seen:
            continue
        seen.add(key)
        result = classify(found, cfg)
        if result.excluded:
            excluded += 1
            continue
        reasons = []
        if result.industry != "unknown":
            reasons.append(f"industry:{result.industry}")
        if "corporate legal form" in result.signals:
            reasons.append("legal_form")
        if found.website:
            reasons.append("website")
        if found.place_type in ("works", "industrial_site"):
            reasons.append("works")
        score = result.relevance
        if _is_branch(found, cfg, repeated=names[fold(found.name)] > 1):
            reasons.append("branch")
            score = max(0, score - BRANCH_PENALTY)
        distance = None
        if found.lat is not None and found.lon is not None:
            # None outside the region the distance rule trusts; the entry stays, without a distance.
            km = distance_from_center(found.lat, found.lon, place.latitude, place.longitude)
            distance = None if km is None else round(km, 1)
        rows.append({
            "name": found.name, "kind": found.tags.get("office", "") or found.tags.get("man_made", ""),
            "address": ", ".join(p for p in (" ".join(filter(None, (found.street, found.housenumber))), found.postcode) if p),
            "website": found.website, "source": found.source_url, "distance_km": distance,
            "score": score, "reasons": reasons,
        })
    rows.sort(key=lambda r: (-r["score"], r["distance_km"] if r["distance_km"] is not None else 99.0, r["name"]))
    return rows, excluded
