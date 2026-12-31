"""Combines the single checked findings of a company into facts.

It starts from the findings before `engine.merge()`, which keeps one per fact. Here every finding stays linked, also one
that lost. Only values that exclude each other can contradict: two managing directors are two facts. A contradiction is
decided only by time (both dated, at least 12 months apart). Otherwise it stays visible and the fact is contested.
The same findings and the same day give the same facts, in any order.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import date

from app.discovery.normalize import normalize_city, normalize_street, tokens
from app.research.attribution import JOB_AD, _town_parts, same_town
from app.research.claims import Site
from app.research.config import Intelligence
from app.research.dates import last_day
from app.research.engine import _rounds
from app.research.estimates import SINGLE_SITE, site_headcounts, stated_range
from app.research.facts import (
    CONTESTED, CURRENT, EXPIRED, MANUAL, ORDER, UPCOMING, Evidence, Fact, Standing, best_state, confidence_of, independent, months_apart, standing,
)
from app.research.headcount import _places

Item = tuple[Evidence, Standing]
Agree = Callable[[Evidence, Evidence], bool]
NEWER_BY_MONTHS = 12
_ON_SITE = frozenset({"production", "laboratory", "warehouse", "shifts", "office_first"})
_PERSON_TITLES = frozenset({"dr", "prof", "dipl", "ing", "kfm", "mag", "med", "h", "c", "mba", "msc", "bsc", "phd", "herr", "frau", "mr", "mrs", "ms"})


def resolve(evidence: Iterable[Evidence], sites: Sequence[Site], today: date, config: Intelligence, *, minimum: int) -> list[Fact]:
    """All facts of one company, with a headcount per site. `minimum` is the number of people a site needs."""
    groups: dict[tuple[object, ...], list[Item]] = defaultdict(list)
    for e in sorted(evidence, key=lambda e: e.order):
        groups[_key(e)].append((e, standing(e, today, config)))
    _merge_vacancies(groups)
    facts: list[Fact] = []
    for key in sorted(groups, key=str):
        items = groups[key]
        if key[0] == "buying_signal" and key[1] != "relevant_vacancy":
            facts += [_event(event, today) for event in _events(items, config.event_days)]
        else:
            facts.append(_fact(items, _AGREE.get(str(key[0]), lambda a, b: True)))
    facts = _exclusive(facts)
    facts = _same_town(facts)
    facts = _against_company_wide(facts)
    facts = _still_at_work(facts)
    return [*facts, *site_headcounts(sites, facts, minimum)]


# ------------------------------------------------------------------ which findings speak of the same thing
def _merge_vacancies(groups: dict[tuple[object, ...], list[Item]]) -> None:
    """One advertisement read with a shorter and a longer title is one vacancy: the same sentence of the same page."""
    seen: dict[tuple[str, str], tuple[object, ...]] = {}
    for key in sorted((k for k in groups if k[:2] == ("hiring", "vacancy")), key=str):
        marks = {(e.url, " ".join(tokens(e.quotation))) for e, _ in groups[key]}
        first = next((seen[m] for m in sorted(marks) if m in seen), None)
        if first is not None:
            groups[first] += groups.pop(key)
        seen.update({m: first or key for m in marks})


def _town_of(e: Evidence) -> str:
    return str((e.site or {}).get("town") or e.place or "")


def _key(e: Evidence) -> tuple[object, ...]:
    words = " ".join(tokens(e.value))
    if e.field == "employee_count":
        if e.details.get("machine_readable"):
            return e.field, "markup"
        town = _town_of(e) if e.scope in ("location", "regional") else ""
        return e.field, e.scope, " ".join(_town_parts(town)) if town else ""
    if e.field == "decision_maker":
        return e.field, " ".join(w for w in tokens(e.value) if w not in _PERSON_TITLES)
    if e.field == "benefit":
        return e.field, e.detail, words if e.detail in (None, "other") else ""
    if e.field == "hiring":
        if e.detail in ("openings", "no_vacancies"):
            return e.field, e.detail
        return e.field, "vacancy", " ".join(tokens(JOB_AD.sub(" ", e.value))), normalize_city(e.place)
    if e.field == "buying_signal":
        return e.field, e.detail, words if e.detail == "relevant_vacancy" else normalize_city(_event_town(e))
    if e.field == "location":
        if e.site:
            return e.field, normalize_city(e.site.get("town")), e.site.get("postcode") or "", normalize_street(e.site.get("street"))
        # "Hauptstr. 8a" and "Hauptstraße 8a, DEUTSCHLAND" are one address.
        return e.field, " ".join(w for w in normalize_street(e.value).split() if w not in ("deutschland", "germany", "d"))
    if e.field in ("site_list", "company_status", "legal_name", "industry"):
        return (e.field,)
    return e.field, e.detail or words


def _event_town(e: Evidence) -> str:
    places = [e.place] if e.place else _places(e.quotation)
    return places[0] if len(places) == 1 else ""


def _count(e: Evidence) -> int | None:
    return int(e.value) if e.value.isdigit() else None


def _counts_agree(a: Evidence, b: Evidence) -> bool:
    if _count(a) is None or _count(b) is None:
        return a.value == b.value
    return a.value == b.value or _rounds(a, b) or _rounds(b, a)


def _same_role(a: Evidence, b: Evidence) -> bool:
    """"CEO" and "Geschäftsführer" are one role. A title without a persona contradicts nothing."""
    x, y = a.details.get("persona"), b.details.get("persona")
    return x == y or x is None or y is None


def _same_sites(a: Evidence, b: Evidence) -> bool:
    def towns(e: Evidence) -> set[str]:
        return {normalize_city(str(t)) for t in e.details.get("towns") or ()}
    return a.detail == b.detail and towns(a) == towns(b)


_AGREE: dict[str, Agree] = {
    "employee_count": _counts_agree, "decision_maker": _same_role, "site_list": _same_sites,
    "company_status": lambda a, b: a.detail == b.detail, "legal_name": lambda a, b: tokens(a.value) == tokens(b.value),
}


# ------------------------------------------------------------------ one fact
def _newest(items: Iterable[Item]) -> str | None:
    return max((s.holds_on for _, s in items if s.holds_on), key=lambda d: (last_day(d), d), default=None)


def _outdated_by(losers: Sequence[Item], winners: Sequence[Item]) -> bool:
    """Whether time decides: everything on both sides is dated, and the losing side is at least 12 months older."""
    newest = _newest(winners)
    return newest is not None and all(s.holds_on for _, s in (*losers, *winners)) and all(months_apart(str(s.holds_on), newest) >= NEWER_BY_MONTHS for _, s in losers)


def _all_agree(items: Sequence[Item], agree: Agree) -> bool:
    return all(agree(a, b) for n, (a, _) in enumerate(items) for b, _ in items[n + 1:])


def _fact(items: Sequence[Item], agree: Agree) -> Fact:
    valid = [i for i in items if i[1].state != EXPIRED] or list(items)
    old = [i for i in items if i not in valid]
    manual = [i for i in valid if i[0].quality == MANUAL]
    if manual and _all_agree(manual, agree):  # a person decided
        winners = [i for i in valid if agree(i[0], manual[0][0])]
        return _build(winners, earlier=old, differs=[i for i in valid if i not in winners])
    if _all_agree(valid, agree):
        return _build(valid, earlier=old)
    newest = _newest(valid)
    heads = [i for i in valid if i[1].holds_on == newest] if newest else []
    if heads:
        winners = [i for i in valid if all(agree(i[0], h) for h, _ in heads)]
        losers = [i for i in valid if i not in winners]
        dated = [i for i in winners if i[1].holds_on]
        if winners and _all_agree(winners, agree) and _outdated_by(losers, dated):
            return _build(winners, earlier=[*old, *losers])
    return _build(valid, earlier=old, contested=True)


def _shown(items: Sequence[Item]) -> Item:
    """The evidence whose value is shown: a person's, then the most exact one, then the most current one."""
    def rank(item: Item) -> tuple[object, ...]:
        e, s = item
        count = _count(e) if e.field == "employee_count" else None
        return e.quality != MANUAL, stated_range(count, e.quotation).width if count is not None else 0, ORDER.index(s.state), e.field == "decision_maker" and e.details.get("persona") is None, e.order
    return min(items, key=rank)


def _build(items: Sequence[Item], *, earlier: Sequence[Item] = (), differs: Sequence[Item] = (), contested: bool = False) -> Fact:
    e, _ = _shown(items)
    state = best_state(s.state for _, s in items)
    dated = min(items, key=lambda i: (ORDER.index(i[1].state), i[0].order))[1]
    everything = [*((i, "conflicts" if contested else "supports") for i in items), *((i, "earlier") for i in earlier), *((i, "differs") for i in differs)]
    details: dict[str, object] = {
        **_about(e, items), "freshness": state, "date": dated.holds_on, "date_basis": dated.basis, "since": next((s.since for _, s in items if s.since), None),
        "sources": len(independent(e for e, _ in items)), "source_quality": min((e.quality for e, _ in items), key=_QUALITY.index),
        "seen_on": max(e.seen_on for e, _ in items).isoformat(),
        "evidence": [_link(i, role) for i, role in sorted(everything, key=lambda x: (x[1], x[0][0].order))]}
    if contested:
        details["values"] = sorted({str(x.detail if e.field == "decision_maker" else _value(x)) for x, _ in items}, key=lambda v: (len(v), v) if v.isdigit() else (0, v))
    ids = tuple(sorted({x.id for (x, _), _ in everything if not x.live}))
    return Fact(e.field, _value(e), CONTESTED if contested else state, CONTESTED if contested else confidence_of(items), ids, {k: v for k, v in details.items() if v is not None})


_QUALITY = (MANUAL, "official", "register", "press", "directory")
_BY_DETAIL = frozenset({"meals", "benefit", "work_type", "buying_signal", "company_status"})


def _value(e: Evidence) -> str:
    return str(e.detail) if e.field in _BY_DETAIL and e.detail else e.value


def _link(item: Item, role: str) -> dict[str, object]:
    e, s = item
    r = stated_range(int(e.value), e.quotation) if e.field == "employee_count" and e.value.isdigit() and not e.details.get("machine_readable") else None
    return {k: v for k, v in {
        "low": r.low if r else None, "high": r.high if r else None,
        "id": e.id, "live": e.live or None, "role": role, "value": e.value, "quotation": e.quotation, "url": e.url, "page": e.page, "kind": e.kind, "quality": e.quality,
        "publisher": e.publisher, "date": s.holds_on, "date_basis": s.basis, "state": s.state, "seen_on": e.seen_on.isoformat()}.items() if v is not None}


def _about(e: Evidence, items: Sequence[Item]) -> dict[str, object]:
    """What later phases need, by field."""
    if e.field == "employee_count":
        if e.details.get("machine_readable"):
            return {"scope": e.scope, "machine_readable": True}
        r = stated_range(int(e.value), e.quotation)
        return {"scope": e.scope, "town": _town_of(e) or None if e.scope == "location" else None, "place": e.place, "site": e.site, "low": r.low, "high": r.high, "wording": r.wording}
    if e.field == "decision_maker":
        return {"title": e.detail, "persona": e.details.get("persona"), "titles": sorted({x.detail for x, _ in items if x.detail})}
    if e.field == "site_list":
        towns = [t for x, _ in items for t in _places(x.quotation)] if e.detail == SINGLE_SITE else []
        return {"kind": e.detail, "towns": e.details.get("towns"), "named_towns": list(dict.fromkeys(towns)),
                "field_staff": next((x.details["field_staff"] for x, _ in items if x.details.get("field_staff")), None)}
    if e.field == "location":
        return {"town": _town_of(e) or None, "site": e.site, "spellings": sorted({x.value for x, _ in items})}
    if e.field in ("meals", "benefit"):
        return {"words": sorted({x.value for x, _ in items})}
    if e.field == "hiring":
        return {"kind": e.detail if e.detail in ("openings", "no_vacancies") else "vacancy", "place": e.place, "persona": e.details.get("persona"), "relevant_role": e.details.get("relevant_role")}
    if e.field == "buying_signal":
        return {k: e.details.get(k) for k in ("status", "topic", "relevance", "persona")} | {"town": _event_town(e) or None, "words": sorted({x.value for x, _ in items})}
    if e.field == "industry":
        return {k: e.details.get(k) for k in ("live_confidence", "live_reason")}
    return {}


# ------------------------------------------------------------------ events
def _events(items: Sequence[Item], days: int) -> list[list[Item]]:
    """Reports within `days` of the FIRST date of an event belong to it, so events never grow by chaining. Reports without
    a date form one event of their own."""
    dated = sorted((i for i in items if i[1].holds_on), key=lambda i: (last_day(str(i[1].holds_on)), i[0].quotation, i[0].order))
    out: list[list[Item]] = []
    first = None
    for item in dated:
        day = last_day(str(item[1].holds_on))
        if first is None or (day - first).days > days:
            out.append([])
            first = day
        out[-1].append(item)
    undated = [i for i in items if not i[1].holds_on]
    return out + ([undated] if undated else [])


def _event(items: Sequence[Item], today: date) -> Fact:
    """A plan whose day has passed is history once the step is reported as done. If the day lies ahead, one of both is wrong."""
    plans = [i for i in items if i[0].details.get("status") == "planned"]
    done = [i for i in items if i not in plans]
    if not (plans and done):
        fact = _fact(items, lambda a, b: True)
    elif all(s.holds_on and last_day(s.holds_on) <= today for _, s in plans):
        fact = _build(done, earlier=plans)
    else:
        fact = _build(items, contested=True)
        fact = replace(fact, details={**fact.details, "statuses": sorted({str(e.details.get("status")) for e, _ in items})})
    dates = sorted({str(s.holds_on) for _, s in items if s.holds_on})
    return replace(fact, details={**fact.details, "dates": dates}) if len(dates) > 1 else fact


# ------------------------------------------------------------------ facts that exclude each other
def _contest(fact: Fact, reason: str) -> Fact:
    return replace(fact, state=CONTESTED, confidence=CONTESTED, details={**fact.details, "contradiction": reason})


def _dates(fact: Fact) -> list[str | None]:
    return [item.get("date") for item in fact.details["evidence"] if item["role"] in ("supports", "conflicts")]


def _fact_outdated_by(loser: Fact, winner: Fact) -> bool:
    old, new = _dates(loser), _dates(winner)
    if not all(old) or not all(new):
        return False
    newest = max(map(str, new), key=lambda d: (last_day(d), d))
    return all(months_apart(str(d), newest) >= NEWER_BY_MONTHS for d in old)


def _sides(fact: Fact) -> tuple[str, bool] | None:
    """(question, answer) for facts of which only one answer can be true."""
    if fact.field == "meals" and fact.value in ("canteen", "no_canteen"):
        return "canteen", fact.value == "canteen"
    if fact.field == "work_type" and (fact.value == "fully_remote" or fact.value in _ON_SITE):
        return "on site", fact.value in _ON_SITE
    if fact.field == "hiring":
        return "vacancies", fact.details["kind"] != "no_vacancies"
    return None


def _exclusive(facts: Sequence[Fact]) -> list[Fact]:
    out = list(facts)
    for n, fact in enumerate(facts):
        side = _sides(fact)
        rivals = [f for f in facts if side and _sides(f) == (side[0], not side[1]) and f.state != EXPIRED] if fact.state != EXPIRED else []
        if not rivals:
            continue
        said = ", ".join(sorted({str(f.value) for f in rivals}))
        if any(_fact_outdated_by(fact, r) for r in rivals):
            out[n] = replace(fact, state=EXPIRED, details={**fact.details, "replaced_by": said})
        elif not all(_fact_outdated_by(r, fact) for r in rivals):
            out[n] = _contest(fact, f"another statement says: {said}")
    return out


def _same_town(facts: Sequence[Fact]) -> list[Fact]:
    """"Neustadt" and "Neustadt an der Aisch" are grouped apart, because one short name can fit several towns. If their numbers
    cannot both be true, that has to show."""
    out = list(facts)
    sites = [(n, f) for n, f in enumerate(facts) if f.field == "employee_count" and f.details.get("scope") == "location" and f.state != EXPIRED and not f.details.get("machine_readable")]
    for n, fact in sites:
        for m, other in sites:
            if n == m or not same_town(str(fact.details["town"]), str(other.details["town"])):
                continue
            if int(fact.details["low"]) <= int(other.details["high"]) and int(other.details["low"]) <= int(fact.details["high"]):
                continue
            if _fact_outdated_by(fact, other):
                out[n] = replace(fact, state=EXPIRED, details={**fact.details, "replaced_by": other.value})
            elif not _fact_outdated_by(other, fact) and fact.details["source_quality"] != MANUAL:
                out[n] = _contest(fact, f"{other.value} people are stated for {other.details['town']}")
    return out


def _against_company_wide(facts: Sequence[Fact]) -> list[Fact]:
    """A site cannot have more people than the whole company. Markup that differs from the text is only noted."""
    counts = [n for n, f in enumerate(facts) if f.field == "employee_count" and f.state != EXPIRED]
    text = [n for n in counts if not facts[n].details.get("machine_readable")]
    out = list(facts)
    for i in (n for n in text if facts[n].details["scope"] == "location"):
        for j in (n for n in text if facts[n].details["scope"] in ("unspecified", "germany", "global")):
            if int(facts[i].details["low"]) > int(facts[j].details["high"]):
                if facts[i].details["source_quality"] != MANUAL:  # a person's number stands, the page is wrong
                    out[i] = _contest(facts[i], f"{facts[j].value} people are stated for the whole company")
                out[j] = _contest(facts[j], f"{facts[i].value} people are stated for {facts[i].details.get('town')} alone")
    markup = next((facts[n].value for n in counts if facts[n].details.get("machine_readable")), None)
    for n in text:
        if markup and facts[n].details["scope"] == "unspecified" and markup != facts[n].value:
            out[n] = replace(out[n], details={**out[n].details, "markup_says": markup})
    return out


def _still_at_work(facts: Sequence[Fact]) -> list[Fact]:
    """"Insolvent" or "closed" is contested as soon as something newer shows the company at work."""
    out = list(facts)
    for n, fact in enumerate(facts):
        if fact.field != "company_status" or fact.state in (EXPIRED, CONTESTED):
            continue
        since = last_day(str(fact.details["date"])) if fact.details.get("date") else None
        for other in facts:
            if other.field == "hiring" and other.details["kind"] != "no_vacancies" and other.state == CURRENT:
                if since is None or date.fromisoformat(str(other.details["seen_on"])) > since:
                    out[n] = _contest(fact, "the company advertises vacancies")
            elif other.field in ("employee_count", "decision_maker", "buying_signal", "meals", "benefit") and other.state in (CURRENT, UPCOMING) and since and other.details.get("date"):
                if other.details.get("status") != "planned" and last_day(str(other.details["date"])) > since:
                    out[n] = _contest(fact, f"a newer statement shows the company at work ({other.field}, {other.details['date']})")
    return out
