"""Website proposals for companies without one: an exact, unambiguous match of name
and place with a company whose domain is known. Domains are never guessed.

A proposal is never researched and never changes the live record. A person decides.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.discovery.normalize import canonical_domain
from app.research.claims import Site
from app.research.matching import name_key, names_of, same_name, same_town, shared_address, site_identity
from app.research.store import ResearchStore

METHOD = "same_name"


@dataclass(frozen=True)
class NamedCompany:
    company_id: int
    name: str
    website: str | None = None
    legal_name: str | None = None
    sites: tuple[Site, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return names_of(self.name, self.legal_name)


@dataclass(frozen=True)
class Proposal:
    company_id: int
    url: str
    evidence: str


def match_websites(companies: Iterable[NamedCompany], shared_hosts: Sequence[str] = ()) -> list[Proposal]:
    known: dict[str, dict[str, list[NamedCompany]]] = defaultdict(lambda: defaultdict(list))  # name -> owner's domain -> companies
    missing: list[NamedCompany] = []
    for company in sorted(companies, key=lambda c: c.company_id):
        domain = site_identity(company.website, shared_hosts)
        if domain:
            for key in {name_key(n) for n in company.names} - {""}:
                known[key][domain].append(company)
        elif not (company.website or "").strip():
            missing.append(company)
    proposals = []
    for company in missing:
        matches: dict[str, list[NamedCompany]] = defaultdict(list)
        for key in {name_key(n) for n in company.names} - {""}:
            for domain, twins in known.get(key, {}).items():
                matches[domain] += twins
        if len(matches) != 1:
            continue  # nobody, or several owners of this name
        (twins,) = matches.values()
        for twin in twins:
            if any(same_name(company.names, n) for n in twin.names) and (place := _same_place(company, twin)):
                proposals.append(Proposal(
                    company.company_id, f"https://{canonical_domain(twin.website)}/",
                    f"Same name as company {twin.company_id} ({twin.name}), {place}, website {twin.website}"))
                break
    return proposals


def _same_place(company: NamedCompany, twin: NamedCompany) -> str | None:
    """What the addresses have in common. Without that it may be a namesake: every town has a "Bauhof"."""
    if address := shared_address(company.sites, twin.sites):
        return f"same {address}"
    return "same town" if same_town(company.sites, twin.sites) else None


def read_companies(live_db: Path) -> list[NamedCompany]:
    """Active companies of the live database, opened read-only."""
    db = sqlite3.connect(f"{live_db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT id, name, website, legal_name, city, postal_code, street FROM companies WHERE coalesce(discovery_status, '') <> 'excluded'").fetchall()
        sites: dict[int, list[Site]] = defaultdict(list)
        for company_id, *place in db.execute("SELECT company_id, city, postal_code, street FROM company_locations WHERE city IS NOT NULL"):
            sites[company_id].append(Site(*place))
    finally:
        db.close()
    return [
        NamedCompany(*row[:4], tuple(dict.fromkeys(([Site(*row[4:])] if row[4] else []) + sites[row[0]]))) for row in rows]


def store_proposals(store: ResearchStore, companies: Iterable[NamedCompany], shared_hosts: Sequence[str] = ()) -> int:
    proposals = match_websites(companies, shared_hosts)
    with store.transaction():
        for proposal in proposals:
            store.propose_website(proposal.company_id, proposal.url, METHOD, proposal.evidence)
    return len(proposals)
