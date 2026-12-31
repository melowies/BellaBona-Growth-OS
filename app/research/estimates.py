"""The headcount of one site: verified, estimated, uncertain or unknown.

  verified   stated for the site, all checks passed. That a person confirmed it is a separate property.
  estimated  both bounds rest on evidence, and the range lies on one side of the minimum
  uncertain  there is evidence, but the range crosses the minimum or a bound is unsupported
  unknown    nothing usable

Company-wide staff is never split between sites and nothing is derived from floor space, revenue or averages. The capacity
of an office is no headcount: the checks reject it, so it cannot become a bound. Which methods were tried on real companies
and dropped, because they served none: docs/phase4/4c-intelligence.md, section 7.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.discovery.normalize import normalize_city
from app.research.attribution import same_town
from app.research.claims import Site
from app.research.engine import _ABOUT, _MORE_THAN, _UP_TO
from app.research.facts import CONTESTED, ESTIMATED, EXPIRED, LOW, MANUAL, SINGLE_SITE, SITE_HEADCOUNT, UNCERTAIN, UNDATED, UNKNOWN, VERIFIED, Fact
from app.research.headcount import labelled_above, mentions

STATED, UPPER_BOUND = "stated", "upper_bound"
METHODS = {
    STATED: "The number is stated for this site.",
    SINGLE_SITE: "The company states how many people it employs and that it has exactly one site.",
    UPPER_BOUND: "The site cannot have more people than a count that includes it.",
}
_COMPANY_WIDE = ("unspecified", "germany", "global")


@dataclass(frozen=True)
class Range:
    low: int
    high: int
    wording: str | None = None  # about | more_than | almost, None for an exact figure

    @property
    def width(self) -> int:
        return self.high - self.low


def _step(value: int) -> int:
    """The unit a number is rounded to, as it is written: 600 to hundreds, 120 to tens, 112 to ones."""
    step = 1
    while value % (step * 10) == 0 and step * 10 <= value:
        step *= 10
    return step


def _grid(value: int) -> int:
    """How coarse a rounded figure is. 45 and 250 are rounded to 5 and 50, not to 1 and 10."""
    step = _step(value)
    return step * 5 if value > 10 * step and value // step % 10 == 5 else step


def stated_range(value: int, quotation: str) -> Range:
    """What the wording of a figure leaves open. "Rund 600" is a number rounded to hundreds, "über 600" stays below the
    next hundred, "über 45" below 50. This reads how the number is written and assumes nothing about the company."""
    flat = quotation.replace("\n", " ")
    hits = [m for m in mentions(flat) if m.value == value] or [m for m in labelled_above(quotation) if m.value == value]
    before = flat[: hits[0].start] if hits else ""
    after = flat[hits[0].num_end:] if hits else ""
    step = _grid(value)
    half = (step + 1) // 2 if step > 1 else 0  # outward
    if _ABOUT.search(before):
        return Range(value - half, value + half, "about")
    if _MORE_THAN.search(before) or re.match(r"\s?\+", after):
        return Range(value, value + step if step > 1 else (value // 10 + 1) * 10, "more_than")
    if _UP_TO.search(before):
        return Range(value - half, value, "almost")
    return Range(value, value)


def range_of(fact: Fact) -> Range:
    return Range(int(fact.details["low"]), int(fact.details["high"]), fact.details.get("wording"))


@dataclass(frozen=True)
class _Known:
    """The facts an estimate may use."""

    at_sites: tuple[Fact, ...]
    wide: tuple[Fact, ...]
    site_list: Fact | None
    other_towns: tuple[str, ...]


def _known(facts: Sequence[Fact], sites: Sequence[Site]) -> _Known:
    counts = [f for f in facts if f.field == "employee_count" and not f.details.get("machine_readable")]
    towns = {str(f.details["town"]) for f in facts if f.field in ("location", "employee_count") and f.details.get("town") and f.state != EXPIRED}
    return _Known(
        tuple(f for f in counts if f.details["scope"] == "location"), tuple(f for f in counts if f.details["scope"] in _COMPANY_WIDE),
        next((f for f in facts if f.field == "site_list"), None), tuple(sorted(towns | {s.town for s in sites})))


def site_headcounts(sites: Sequence[Site], facts: Sequence[Fact], minimum: int) -> list[Fact]:
    """One fact per known site, and one per further place for which the company states a number."""
    known = _known(facts, sites)
    unique = sorted(dict.fromkeys(sites), key=lambda s: (normalize_city(s.town), s.postcode or "", s.street or ""))
    is_known = bool(unique)
    if not unique:  # without a site in the live records, the addresses the company itself gives
        addresses = [f.details.get("town") for f in facts if f.field == "location" and f.usable]
        unique = [Site(t) for t in sorted({str(t) for t in addresses if t})]
    out = [_site(site, known, sum(same_town(site.town, s.town) for s in unique) > 1, minimum, is_known=is_known) for site in unique]
    for fact in known.at_sites:
        place = str(fact.details["town"])
        if not any(same_town(place, s.town) for s in unique):
            out.append(_site(Site(place), known, False, minimum, is_known=False))
    return out


def _site(site: Site, known: _Known, shares_town: bool, minimum: int, *, is_known: bool = True) -> Fact:
    base: dict[str, object] = {"site": {"town": site.town, "postcode": site.postcode, "street": site.street}, "known_site": is_known, "minimum": minimum}
    notes: list[str] = []
    here = [f for f in known.at_sites if same_town(str(f.details["town"]), site.town)]
    including = list(known.wide)
    if shares_town:  # "80 people in Musterstadt" with two addresses there: true for the town, and an upper bound for each
        including += here
        here = []
    notes += [f"An expired statement gives {f.value} people ({f.details.get('date')})." for f in here if f.state == EXPIRED]
    usable = min((f for f in here if f.usable), key=lambda f: (f.details["source_quality"] != MANUAL, range_of(f).width), default=None)
    contested = [f for f in here if f.contested]
    if usable and (not contested or usable.details["source_quality"] == MANUAL):  # a person's number stands
        return _stated(usable, base, notes)
    if doubtful := contested or [f for f in here if f.state == UNDATED]:
        return _doubtful(doubtful, base, notes)

    wide = [f for f in including if f.usable]
    notes += [f"The count for {_scope(f)} is not used, because it is {f.state.replace('_', ' ')}." for f in including if not f.usable]
    if any(f.contested for f in including):
        return _unknown(base, notes)
    single = _single_site(site, wide, known, base, notes, minimum, shares_town=shares_town)
    if single is not None:
        return single
    if not wide:
        return _unknown(base, notes)
    smallest = min(wide, key=lambda f: (range_of(f).high, str(f.value), str(f.details["scope"])))
    return _result(UNCERTAIN, UPPER_BOUND, None, range_of(smallest).high, [smallest], base, LOW, [
        f"The site belongs to the {smallest.value} people counted for {_scope(smallest)}.", *_reading(smallest)],
        [*notes, "How many of them work at this site is not stated, so there is no lower bound."])


def _scope(fact: Fact) -> str:
    return {"unspecified": "the company", "germany": "Germany", "global": "the company worldwide"}.get(str(fact.details["scope"]), str(fact.details.get("town")))


def _single_site(site: Site, wide: Sequence[Fact], known: _Known, base: Mapping[str, object], notes: list[str], minimum: int, *, shares_town: bool) -> Fact | None:
    listed = known.site_list
    if listed is None or listed.details.get("kind") != SINGLE_SITE or not wide:
        return None
    if not listed.usable:
        notes.append(f"The statement that there is one site is not used, because it is {listed.state.replace('_', ' ')}.")
        return None
    if shares_town:
        notes.append(f"The company says it has one site, but several addresses in {site.town} are known.")
        return None
    named = listed.details.get("named_towns") or ()
    elsewhere = [t for t in (*known.other_towns, *named) if not same_town(t, site.town)]
    if elsewhere:
        notes.append(f"The company says it has one site, but {', '.join(dict.fromkeys(elsewhere))} is named as well.")
        return None
    ranges = [range_of(f) for f in wide]
    low, high = max(r.low for r in ranges), min(r.high for r in ranges)
    if low > high:
        notes.append("The company-wide counts do not fit together, although there is only one site.")
        return None
    assumptions = ["Everybody the company employs belongs to its only site.", *(x for f in wide for x in _reading(f))]
    field_staff = listed.details.get("field_staff")
    one_side = low >= minimum or high < minimum
    if field_staff:
        notes.append(f"The pages mention people who work elsewhere (\"{field_staff}\"), so the lower bound is not supported.")
    if not one_side:
        notes.append(f"The range crosses the minimum of {minimum}.")
    return _result(ESTIMATED if one_side and not field_staff else UNCERTAIN, SINGLE_SITE, low, high, [*wide, listed], base, LOW, assumptions, notes)


def _reading(fact: Fact) -> list[str]:
    r = range_of(fact)
    return [f"\"{fact.value}\" is a rounded figure and is read as {r.low} to {r.high}."] if r.wording else []


def _stated(fact: Fact, base: Mapping[str, object], notes: list[str]) -> Fact:
    r = range_of(fact)
    return _result(VERIFIED, STATED, r.low, r.high, [fact], base, fact.confidence, _reading(fact), notes, value=fact.value, state=fact.state)


def _doubtful(facts: Sequence[Fact], base: Mapping[str, object], notes: Sequence[str]) -> Fact:
    """Every number that is stated stays visible, and the range covers all of them."""
    fact = facts[0]
    values = sorted({int(item["value"]) for f in facts for item in f.details["evidence"] if item["role"] in ("supports", "conflicts")})
    if not fact.contested:
        reason = "Nothing shows when the statement was true."
    elif len(values) > 1:
        reason = f"Different numbers are stated: {', '.join(map(str, values))}."
    else:
        reason = "The number contradicts the count for the whole company."
    ranges = [stated_range(int(item["value"]), str(item["quotation"])) for f in facts for item in f.details["evidence"] if item["role"] in ("supports", "conflicts")]
    notes = [reason, *notes]
    return _result(UNCERTAIN, STATED, min(r.low for r in ranges), max(r.high for r in ranges), facts, base, CONTESTED if fact.contested else LOW, [x for f in facts for x in _reading(f)], notes, value=", ".join(map(str, values)), state=fact.state)


def _unknown(base: Mapping[str, object], notes: Iterable[str]) -> Fact:
    return Fact(SITE_HEADCOUNT, None, UNKNOWN, None, (), {**base, "label": UNKNOWN, "low": None, "high": None, "notes": list(notes)})


def _result(
    label: str, method: str, low: int | None, high: int, inputs: Sequence[Fact], base: Mapping[str, object], confidence: str | None, assumptions: Sequence[str],
    notes: Sequence[str], *, value: str | None = None, state: str | None = None,
) -> Fact:
    evidence = [{**item, "field": fact.field} for fact in inputs for item in fact.details["evidence"] if item["role"] == "supports" or fact.contested]
    return Fact(
        SITE_HEADCOUNT, value or (f"up to {high}" if low is None else str(low) if low == high else f"{low}-{high}"), state or label, confidence,
        tuple(sorted({i for fact in inputs for i in fact.finding_ids})),
        {**base, "label": label, "low": low, "high": high, "method": method, "method_text": METHODS[method], "assumptions": list(dict.fromkeys(assumptions)), "notes": list(notes),
         "evidence": evidence, "urls": list(dict.fromkeys(str(item["url"]) for item in evidence)),
         "confirmed_by_person": method == STATED and any(item["quality"] == "manual" for item in evidence)})
