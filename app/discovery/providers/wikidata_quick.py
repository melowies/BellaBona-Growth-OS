"""Companies from Wikidata for the quick search, used when no map service answers the server.

Wikidata knows far fewer businesses than the map, and mostly the larger ones. It also holds schools, clubs, museums
and stations with a website: only entries whose recorded type is a business are kept. Nothing is added to an entry.
"""

from __future__ import annotations

import re

from app.discovery.normalize import normalize_website
from app.discovery.types import RawCandidate

ENDPOINT = "https://query.wikidata.org/sparql"
# One query only: the service limits requests strictly, and entries with a position of their own add almost none.
_QUERY = ('SELECT ?item ?itemLabel ?typeLabel ?website WHERE {{ SERVICE wikibase:around {{ ?hq wdt:P625 ?coord . '
          'bd:serviceParam wikibase:center "Point({lon:.5f} {lat:.5f})"^^geo:wktLiteral ; wikibase:radius "{radius:g}" . }} '
          '?item wdt:P159 ?hq ; wdt:P856 ?website ; wdt:P31 ?type . FILTER NOT EXISTS {{ ?item wdt:P576 ?gone }} '
          'SERVICE wikibase:label {{ bd:serviceParam wikibase:language "de,en". }} }} LIMIT 1200')
# German type labels. One excluded type removes the entry, whatever else it is.
_BUSINESS = re.compile(r"unternehm|gewerbebetrieb|verlag|hersteller|brauerei|bank|sparkasse|versicherung|holding|aktiengesellschaft|"
                       r"dienstleister|tochtergesellschaft|konsumgenossenschaft|eingetragene genossenschaft|stadtwerk|gemeindewerk", re.IGNORECASE)
_NOT_A_COMPANY = re.compile(r"schul|gymnasium|universit|hochschul|museum|verein|bibliothek|kirche|pfarr|gemeinde der|stadt in|gro(ß|ss)stadt|"
                            r"gericht|beh(ö|oe)rde|bahnhof|theater|kino|stiftung|non-profit|nichtregierung|archiv|zeitschrift|feuerwehr|"
                            r"forschung|institut|fakult|verband|mannschaft|gewerkschaft|studenten|studier|hilfsorganisation", re.IGNORECASE)


def query(latitude: float, longitude: float, radius_km: float) -> str:
    """Entries whose headquarters is a place around the point."""
    return _QUERY.format(lat=latitude, lon=longitude, radius=radius_km)


def parse(bindings: list[dict]) -> list[RawCandidate]:
    """No position and no distance: Wikidata gives the place of the headquarters, not an address."""
    found: dict[str, tuple[set[str], dict]] = {}
    for row in bindings:
        key = row["item"]["value"].rsplit("/", 1)[-1]
        found.setdefault(key, (set(), row))[0].add(row.get("typeLabel", {}).get("value", ""))
    out = []
    for key, (types, row) in found.items():
        name = row.get("itemLabel", {}).get("value", "").strip()
        if not name or name == key or any(_NOT_A_COMPANY.search(t) for t in types) or not any(_BUSINESS.search(t) for t in types):
            continue
        kind = "it" if any("software" in t.casefold() for t in types) else "company"
        url = f"https://www.wikidata.org/wiki/{key}"
        out.append(RawCandidate(
            source="wikidata", source_id=key, source_url=url, name=name, website=normalize_website(row.get("website", {}).get("value")),
            tags={"office": kind}, place_type="office", excerpt=f"Wikidata {key}: {name}", verification="inferred", extraction="directory_public"))
    return out
