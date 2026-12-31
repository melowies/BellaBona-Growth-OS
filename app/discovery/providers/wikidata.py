"""Wikidata discovery (CC0 data) through the public SPARQL endpoint.

Independent of OpenStreetMap: provides published employee counts, websites and industries for
companies located (or headquartered) inside the search radius. Queries are deliberately small
and sequential because the endpoint rate-limits aggressively; 429 responses are retried with the
server's Retry-After.
"""

from __future__ import annotations

import json
import re
import time

from app.discovery.http import FetchError
from app.discovery.normalize import normalize_website
from app.discovery.providers.base import ProviderContext
from app.discovery.types import ProviderResult, ProviderUnavailable, RawCandidate

SOURCE_KEY = "wikidata"
_POINT = re.compile(r"Point\(\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\)")

# Roots of the company class tree: business, company, enterprise. Clubs, courts, museums,
# magazines and other non-commercial items are not subclasses of these and are never returned.
_COMPANY_TYPES = "wd:Q4830453 wd:Q783794 wd:Q6881511"
_COMPANY_FILTER = "?item wdt:P31/wdt:P279* ?root . VALUES ?root {{ {types} }} FILTER NOT EXISTS {{ ?item wdt:P576 ?dissolved }}"

QUERIES: dict[str, str] = {
    # Any item inside the radius that publishes an employee count.
    "employees": """
SELECT ?item ?itemLabel ?coord ?website ?employees ?empTime ?industryLabel WHERE {{
  SERVICE wikibase:around {{ ?item wdt:P625 ?coord . bd:serviceParam wikibase:center "Point({lon} {lat})"^^geo:wktLiteral . bd:serviceParam wikibase:radius "{radius}" . }}
  ?item p:P1128 ?es . ?es ps:P1128 ?employees .
  @@F@@
  OPTIONAL {{ ?es pq:P585 ?empTime }}
  OPTIONAL {{ ?item wdt:P856 ?website }}
  OPTIONAL {{ ?item wdt:P452 ?industry }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "de,en". }}
}}""",
    # Companies of common company classes located inside the radius.
    "companies": """
SELECT ?item ?itemLabel ?coord ?website ?employees ?empTime ?industryLabel WHERE {{
  SERVICE wikibase:around {{ ?item wdt:P625 ?coord . bd:serviceParam wikibase:center "Point({lon} {lat})"^^geo:wktLiteral . bd:serviceParam wikibase:radius "{radius}" . }}
  @@F@@
  OPTIONAL {{ ?item wdt:P856 ?website }}
  OPTIONAL {{ ?item p:P1128 ?es . ?es ps:P1128 ?employees . OPTIONAL {{ ?es pq:P585 ?empTime }} }}
  OPTIONAL {{ ?item wdt:P452 ?industry }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "de,en". }}
}}""",
    # Companies whose headquarters (P159) is a located place inside the radius.
    "headquarters": """
SELECT ?item ?itemLabel ?coord ?website ?employees ?empTime ?industryLabel WHERE {{
  SERVICE wikibase:around {{ ?hq wdt:P625 ?coord . bd:serviceParam wikibase:center "Point({lon} {lat})"^^geo:wktLiteral . bd:serviceParam wikibase:radius "{radius}" . }}
  ?item wdt:P159 ?hq .
  @@F@@
  OPTIONAL {{ ?item wdt:P856 ?website }}
  OPTIONAL {{ ?item p:P1128 ?es . ?es ps:P1128 ?employees . OPTIONAL {{ ?es pq:P585 ?empTime }} }}
  OPTIONAL {{ ?item wdt:P452 ?industry }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "de,en". }}
}}""",
}


def build_query(name: str, lat: float, lon: float, radius_km: float) -> str:
    return QUERIES[name].replace("@@F@@", _COMPANY_FILTER).format(lat=f"{lat:.5f}", lon=f"{lon:.5f}", radius=int(radius_km), types=_COMPANY_TYPES)


def parse_bindings(bindings: list[dict], via: str = "item") -> list[RawCandidate]:
    # The headquarters query returns the coordinates of the HQ *place* (a city centre), not of the
    # company's building; the other queries return the item's own P625 position.
    precision = "place" if via == "headquarters" else "item"
    items: dict[str, dict] = {}
    for row in bindings:
        uri = row.get("item", {}).get("value", "")
        qid = uri.rsplit("/", 1)[-1]
        label = row.get("itemLabel", {}).get("value", "")
        if not qid.startswith("Q") or not label or re.fullmatch(r"Q\d+", label):
            continue  # unlabeled items are not usable company names
        entry = items.setdefault(
            qid, {"qid": qid, "name": label, "lat": None, "lon": None, "website": None, "emp": [], "industries": set()}
        )
        match = _POINT.search(row.get("coord", {}).get("value", ""))
        if match and entry["lat"] is None:
            entry["lon"], entry["lat"] = float(match.group(1)), float(match.group(2))
        if "website" in row and not entry["website"]:
            entry["website"] = row["website"]["value"]
        if "industryLabel" in row:
            entry["industries"].add(row["industryLabel"]["value"])
        if "employees" in row:
            try:
                value = int(float(row["employees"]["value"]))
            except ValueError:
                value = None
            if value is not None and value >= 0:
                entry["emp"].append((row.get("empTime", {}).get("value", "")[:10], value))
    out: list[RawCandidate] = []
    for entry in items.values():
        employees: int | None = None
        as_of = ""
        if entry["emp"]:
            # Latest dated statement wins; undated statements fall back to the largest value.
            dated = sorted((e for e in entry["emp"] if e[0]), reverse=True)
            as_of, employees = dated[0] if dated else ("", max(v for _, v in entry["emp"]))
        qid = entry["qid"]
        info = None
        if employees is not None:
            info = f"{employees:,} employees (company-wide, scope not stated, Wikidata{', as of ' + as_of if as_of else ''})".replace(",", ".")
        parts = [f"Wikidata {qid}: '{entry['name']}'"]
        if employees is not None:
            parts.append(f"employees {employees}" + (f" ({as_of})" if as_of else ""))
        if entry["industries"]:
            parts.append("industry " + ", ".join(sorted(entry["industries"])[:3]))
        if entry["website"]:
            parts.append(f"website {entry['website']}")
        out.append(
            RawCandidate(
                source=SOURCE_KEY,
                source_id=qid,
                source_url=f"https://www.wikidata.org/wiki/{qid}",
                name=entry["name"],
                website=normalize_website(entry["website"]),
                lat=entry["lat"],
                lon=entry["lon"],
                employees=employees,
                employees_scope="unspecified" if employees is not None else None,
                coord_precision=precision,
                employee_info=info,
                categories=sorted(entry["industries"]),
                place_type="company",
                excerpt="; ".join(parts),
                verification="inferred",
                extraction="register_public",
                extra={"employee_as_of": as_of or None, "headquarters": False, "via": via, "headquarters_city": via == "headquarters"},
            )
        )
    return out


class WikidataProvider:
    key = SOURCE_KEY
    label = "Wikidata"

    def discover(self, ctx: ProviderContext) -> ProviderResult:
        stats = ctx.http.stats_for(self.key)
        merged: dict[str, RawCandidate] = {}
        succeeded = 0
        errors: list[str] = []
        budget = ctx.settings.time_budget_seconds
        deadline = time.monotonic() + budget if budget else None
        max_requests = ctx.settings.max_requests or 0
        skipped = 0
        for name in QUERIES:
            ctx.checkpoint()
            if deadline is not None and time.monotonic() > deadline:
                skipped += 1
                errors.append(f"{name}: skipped, time budget of {int(budget)}s exhausted (Wikidata rate limiting)")
                ctx.emit(f"Wikidata query '{name}' skipped: time budget exhausted", level="warning")
                continue
            if max_requests and stats.requests >= max_requests:
                skipped += 1
                errors.append(f"{name}: skipped, request limit of {max_requests} reached")
                ctx.emit(f"Wikidata query '{name}' skipped: request limit reached", level="warning")
                continue
            ctx.emit(f"Querying Wikidata ({name})", query=name)
            try:
                result = ctx.http.get(
                    ctx.settings.endpoint or "https://query.wikidata.org/sparql",
                    provider=self.key,
                    params={"query": build_query(name, ctx.center_lat, ctx.center_lon, ctx.radius_km), "format": "json"},
                    headers={"Accept": "application/sparql-results+json"},
                    min_interval=ctx.settings.min_interval_seconds,
                    timeout=ctx.settings.timeout_seconds,
                    max_retries=2,
                    deadline=deadline,
                )
                bindings = json.loads(result.text)["results"]["bindings"]
            except (FetchError, json.JSONDecodeError, KeyError) as exc:
                skipped += 1
                errors.append(f"{name}: {exc}")
                ctx.emit(f"Wikidata query '{name}' failed: {exc}", level="warning")
                continue
            succeeded += 1
            for cand in parse_bindings(bindings, via=name):
                known = merged.get(cand.source_id)
                if known is None:
                    merged[cand.source_id] = cand
                elif known.employees is None and cand.employees is not None:
                    merged[cand.source_id] = cand
        if not succeeded:
            raise ProviderUnavailable("; ".join(errors) or "no Wikidata query succeeded")
        notes = [f"{succeeded}/{len(QUERIES)} queries succeeded"] + errors
        return ProviderResult(
            provider=self.key, candidates=list(merged.values()), requests=stats.requests,
            failed_requests=stats.failures, cache_hits=stats.cache_hits, notes=notes,
            partial=succeeded < len(QUERIES),
        )
