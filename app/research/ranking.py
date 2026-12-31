"""The Top 10 and the companies worth researching next. Deterministic, and never filled up: fewer suitable companies give
a shorter list."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import Company
from app.discovery.normalize import normalize_postcode, normalize_street
from app.research.scoring_config import EVIDENCE, NEEDS_RESEARCH, PEOPLE, STATES, ScoringRules
from app.research.sources.base import OK
from app.research.store import ResearchStore

Entry = dict[str, object]
Keys = Mapping[int, frozenset[str]]
NOT_A_LEAD = "A place on this list is not a qualified lead. Nobody has spoken to these companies."


def order(entry: Entry) -> tuple[object, ...]:
    return (-entry["total"], -entry["components"][EVIDENCE]["points"], -entry["components"].get(PEOPLE, {}).get("points", 0),
            str(entry["name"]).casefold(), entry["company_id"])


def tie_reason(first: Entry, second: Entry) -> str:
    """Why `first` stands before `second` although both have the same total."""
    for key, words in ((EVIDENCE, "stronger and fresher evidence"), (PEOPLE, "better access to a decision maker")):
        a, b = (e["components"].get(key, {}).get("points", 0) for e in (first, second))
        if a != b:
            return f"Same total as {second['name']}; ahead on {words} ({a:g} against {b:g} points)"
    return f"Same total, evidence and contact points as {second['name']}; listed by name"


def rank(entries: Iterable[Entry], rules: ScoringRules, same: Keys | None = None) -> dict[str, object]:
    """`same`: keys that two entries share if they are one company or two of one parent at one address."""
    entries = list(entries)
    states = Counter(str(e["state"]) for e in entries)
    listed = placed(entries, rules, same)
    top = [{**e, "state_label": rules.file.states[str(e["state"])].label, "summary": f"Rank {e['rank']}: {e['name']}, {e['explanation']['text']}"}
           for e in listed[: rules.file.ranking.top]]
    undecided = sorted((e for e in entries if e["state"] == NEEDS_RESEARCH), key=order)[: rules.file.ranking.next]
    return {
        "top": top, "next": [{**e, "state_label": rules.file.states[NEEDS_RESEARCH].label} for e in undecided],
        "researched": len(entries), "suitable": len(listed), "in_top": {s: sum(e["state"] == s for e in top) for s in STATES if rules.ranked(s)},
        "states": {s: {"label": rules.file.states[s].label, "count": states[s]} for s in STATES}, "note": NOT_A_LEAD, "rules_version": rules.version}


def placed(entries: Iterable[Entry], rules: ScoringRules, same: Keys | None = None) -> list[Entry]:
    """Every company that may be ranked, with its rank, also beyond the Top 10. Every rank is given once; where totals are
    equal, `tie_break` says what decided the order."""
    merged = _merged(sorted((e for e in entries if rules.ranked(str(e["state"]))), key=order), same or {})
    return [{**e, "rank": n, "tie_break": tie_reason(e, merged[n]) if n < len(merged) and merged[n]["total"] == e["total"] else None}
            for n, e in enumerate(merged, start=1)]


def _merged(entries: Sequence[Entry], same: Keys) -> list[Entry]:
    """One entry per company. The best one stays and names the others."""
    groups: list[tuple[list[Entry], set[str]]] = []
    for entry in entries:
        keys = set(same.get(int(entry["company_id"]), ()))
        related = [g for g in groups if g[1] & keys]
        if not related:
            groups.append(([entry], keys))
            continue
        first, *others = related  # an entry may show that two earlier ones belong together
        for group in others:
            first[0].extend(group[0])
            first[1].update(group[1])
            groups.remove(group)
        first[0].append(entry)
        first[1].update(keys)
    return [{**best, "also": [{k: e[k] for k in ("company_id", "name", "total")} for e in sorted(rest, key=order)]} for (best, *rest), _ in groups]


def same_company_reader(session_factory: sessionmaker[Session], store: ResearchStore) -> Callable[[Sequence[int]], Keys]:
    """One company with several entries: the same name and website. Or two companies of one parent, by the register, at one address."""
    def read(ids: Sequence[int]) -> Keys:
        parents: dict[int, set[str]] = {}
        for row in store.query(
                "SELECT company_id, url FROM documents d WHERE source = 'gleif' AND kind = 'parent' AND status = ? AND company_id IN (SELECT value FROM json_each(?))"
                " AND id = (SELECT max(n.id) FROM documents n WHERE n.company_id = d.company_id AND n.url = d.url)", (OK, json.dumps(list(ids)))):
            parents.setdefault(row["company_id"], set()).add(row["url"])
        keys: dict[int, frozenset[str]] = {}
        with session_factory() as session:
            for start in range(0, len(ids), 500):
                for company in session.scalars(select(Company).where(Company.id.in_(ids[start: start + 500]))):
                    found = {f"name:{company.campaign_id}:{company.group_key}:{company.domain}"} if company.group_key and company.domain else set()
                    addresses = {(normalize_postcode(p.postal_code), normalize_street(p.street)) for p in company.locations if normalize_postcode(p.postal_code) and p.street}
                    found |= {f"parent:{url}:{postcode}:{street}" for url in parents.get(company.id, ()) for postcode, street in addresses}
                    keys[company.id] = frozenset(found)
        return keys
    return read
