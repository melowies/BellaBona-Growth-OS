"""The GLEIF register of legal entity identifiers (CC0): legal name, registered address, status and parent companies.

The register is asked on every run, with one to a few requests per company, and the answer is matched against the
current name and addresses. A stored record that no longer fits is marked, so that nobody goes on using it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime

from app.db.base import utc_now
from app.discovery.http import FetchError, PoliteHttp
from app.discovery.normalize import DEFAULT_LEGAL_SUFFIXES, normalize_postcode, tokens
from app.research.claims import CompanyContext, Site
from app.research.config import Budget, ResearchConfig
from app.research.markup import redact
from app.research.matching import ExternalRecord, find_match, names_of
from app.research.sources.base import NO_MATCH, OK, UNREACHABLE, CollectedDocument, SourceInfo
from app.research.store import ResearchStore
from app.research.text import clean

KEY = "gleif"
RECORDS = "https://api.gleif.org/api/v1/lei-records"
RECORD, PARENT = "register", "parent"  # kinds of document
MIN_INTERVAL = 1.1  # seconds; the official limit could not be read, see docs/phase4/sources.md
PAGE_SIZE = 100
MAX_POSTCODES = 5
MAX_BYTES = 5_000_000
MAX_SECONDS = 60
# Records the register itself has withdrawn. "LAPSED" only means that a fee was not paid.
_VOID = frozenset({"DUPLICATE", "ANNULLED", "CANCELLED", "PENDING_VALIDATION"})
_LEI = re.compile(r"[A-Z0-9]{18}\d{2}", re.ASCII)
_LONG_FORM = re.compile(
    r"\s+(?:Gesellschaft\s+(?:mit\s+beschränkter\s+Haftung|m\.?\s?b\.?\s?H\b\.?)|Aktiengesellschaft|Kommanditgesellschaft)\b.*$", re.IGNORECASE)


class GleifSource:
    def __init__(self, http: PoliteHttp, store: ResearchStore, config: ResearchConfig) -> None:
        self.info = SourceInfo.from_settings(KEY, config.sources[KEY])
        self._http, self._store, self._shared_hosts = http, store, config.shared_hosts

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        """The company's own record and those of its parents, each as its own kind. Raises FetchError if the register
        cannot be asked: then nothing is known, which is not the same as "no record"."""
        terms = list(dict.fromkeys(filter(None, map(search_term, names_of(company.name, company.legal_name)))))
        found: dict[str, dict] = {}
        too_frequent = False
        for term in terms:
            records, narrowed = self._search(term, company)
            found |= {r["id"]: r for r in records}
            too_frequent = too_frequent or narrowed
        record, reason = find_match(company, list(found.values()), _external, self._shared_hosts)
        if not found and too_frequent:
            reason = "the name is too frequent, and no record of it has a known postcode of the company"
        current: set[str] = set()
        complete = True
        if record is not None:
            document = self._document(record, RECORD, reason)
            current.add(document.url)
            yield document
            for level in ("direct-parent", "ultimate-parent"):
                url = _parent_url(record, level)
                if url is None:
                    continue
                try:
                    parent = self._get(url).get("data")
                    if not _is_record(parent):
                        raise FetchError("unexpected answer", url=url)
                except FetchError as exc:
                    complete = False
                    yield self._empty(url, PARENT, UNREACHABLE, str(exc))
                    continue
                document = self._document(parent, PARENT, f"{level.replace('-', ' ')} of {record['id']}")
                if document.url not in current:  # both levels are often the same company
                    current.add(document.url)
                    yield document
        outdated = self._stored(company_id) - current if complete else set()
        for url in sorted(outdated):
            yield self._empty(url, RECORD, NO_MATCH, f"no longer matched: {reason}" if record is None else "no longer the record of this company or its parent")
        if record is None and not outdated:
            yield self._empty(RECORDS, RECORD, NO_MATCH, reason)

    # ------------------------------------------------------------------- asking
    def _search(self, term: str, company: CompanyContext) -> tuple[list[dict], bool]:
        """The records, and whether the name was too frequent to read them all."""
        records, total = self._ask(term)
        if total <= PAGE_SIZE:
            return records, False
        # A frequent name: ask for the known postcodes only, because a match needs an address anyway.
        postcodes = list(dict.fromkeys(filter(None, (normalize_postcode(s.postcode) for s in company.sites))))
        return [r for postcode in postcodes[:MAX_POSTCODES] for r in self._ask(term, postcode)[0]], True

    def _ask(self, term: str, postcode: str | None = None) -> tuple[list[dict], int]:
        params = {"filter[entity.legalName]": term, "filter[entity.legalAddress.country]": "DE", "page[size]": str(PAGE_SIZE)}
        if postcode:
            params["filter[entity.addresses.postalCode]"] = postcode  # GLEIF refuses the narrower "legalAddress.postalCode"
        answer = self._get(RECORDS, params)
        try:
            records, total = answer["data"], int(answer["meta"]["pagination"]["total"])
        except (KeyError, TypeError, ValueError) as exc:
            raise FetchError("unexpected answer", url=RECORDS) from exc
        if not isinstance(records, list):
            raise FetchError("unexpected answer", url=RECORDS)
        return [r for r in records if _is_record(r) and r["attributes"]["registration"].get("status") not in _VOID], total

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict:
        answer = self._http.get(
            url, provider=KEY, params=params, min_interval=MIN_INTERVAL, cache=False, max_retries=1, max_bytes=MAX_BYTES,
            max_seconds=MAX_SECONDS, headers={"Accept": "application/vnd.api+json"},
        )
        try:
            data = json.loads(answer.content)
        except (ValueError, RecursionError) as exc:
            raise FetchError("the answer is not JSON", url=url) from exc
        if not isinstance(data, dict):
            raise FetchError("unexpected answer", url=url)
        return data

    # ---------------------------------------------------------------- documents
    def _stored(self, company_id: int) -> set[str]:
        """Addresses of the register records this company still counts as its own or its parents'."""
        rows = self._store.query(
            "SELECT url FROM documents d WHERE company_id = ? AND source = ? AND status = ?"
            " AND id = (SELECT max(id) FROM documents n WHERE n.company_id = d.company_id AND n.url = d.url)", (company_id, KEY, OK))
        return {row["url"] for row in rows}

    def _document(self, record: dict, kind: str, reason: str) -> CollectedDocument:
        entity, registration = record["attributes"]["entity"], record["attributes"]["registration"]
        name, updated = _name(record), str(registration.get("lastUpdateDate") or "")[:10]
        lines = [
            "Record of a parent company" if kind == PARENT else "Record of the company",
            f"Legal name: {name}", f"LEI: {record['id']}",
            *(f"{label}: {line}" for label, key in (("Registered address", "legalAddress"), ("Head office", "headquartersAddress"))
              if (line := _address_line(entity.get(key)))),
            f"Entity status: {entity.get('status') or 'unknown'}", f"LEI registration: {registration.get('status') or 'unknown'}",
            f"Register number: {entity.get('registeredAs') or 'not given'}", f"Record updated: {updated or 'unknown'}",
        ]
        return self._result(
            f"{RECORDS}/{record['id']}", kind, OK, None, title=f"{name} (LEI {record['id']})", description=f"Matched by {reason}",
            pages=(clean(redact("\n".join(lines))),), content_type="application/vnd.api+json", published_on=updated or None, published_method="register",
        )

    def _empty(self, url: str, kind: str, status: str, reason: str) -> CollectedDocument:
        return self._result(url, kind, status, reason)

    def _result(self, url: str, kind: str, status: str, reason: str | None, **details) -> CollectedDocument:
        moment: datetime = utc_now()
        return CollectedDocument(
            url=url, source=KEY, kind=kind, status=status, status_reason=reason, retrieved_at=moment, official=self.info.official,
            quality=self.info.quality, publisher="GLEIF", **details)


# ------------------------------------------------------------------- reading records
def search_term(name: str) -> str:
    """The name without its legal form, which the register often writes in full. A comma would mean "or"."""
    words = _LONG_FORM.sub("", name).replace(",", " ").split()
    while len(words) > 1 and all(t in DEFAULT_LEGAL_SUFFIXES for t in tokens(words[-1])):
        words.pop()
    return " ".join(words)


def _is_record(value: object) -> bool:
    try:
        return bool(_LEI.fullmatch(value["id"])) and bool(_name(value)) and isinstance(value["attributes"]["registration"], dict)
    except (KeyError, TypeError):
        return False


def _name(record: dict) -> str:
    name = record["attributes"]["entity"]["legalName"]["name"]
    if not isinstance(name, str):
        raise TypeError("a name must be text")
    return clean(name)[:300]


def _addresses(record: dict) -> tuple[Site, ...]:
    """German addresses only: a five-digit postcode of another country proves nothing."""
    entity = record["attributes"]["entity"]
    found = []
    for address in (entity.get("legalAddress"), entity.get("headquartersAddress")):
        if isinstance(address, dict) and address.get("country") == "DE" and address.get("city"):
            lines = address.get("addressLines")
            postcode = address.get("postalCode")
            streets = [str(line) for line in lines] if isinstance(lines, list) and lines else [None]
            found += [Site(str(address["city"]), str(postcode) if postcode else None, street) for street in streets]
    return tuple(found)


def _address_line(address: object) -> str | None:
    if not isinstance(address, dict):
        return None
    lines = address.get("addressLines") if isinstance(address.get("addressLines"), list) else []
    town = " ".join(str(v) for v in (address.get("postalCode"), address.get("city")) if v)
    return ", ".join(str(v) for v in (*lines, town, address.get("country")) if v) or None


def _external(record: dict) -> ExternalRecord:
    return ExternalRecord(_name(record), _addresses(record))


def _parent_url(record: dict, level: str) -> str | None:
    """Only if the register names a parent; otherwise it links to the reason why there is none."""
    try:
        named = "lei-record" in record["relationships"][level]["links"]
    except (KeyError, TypeError):
        return None
    return f"{RECORDS}/{record['id']}/{level}" if named else None  # built here, never taken from the answer
