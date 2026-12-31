"""What a researched company is to us: confirmed match, estimated fit, still open, or excluded. Separate from its points.

A positive needs usable evidence. A negative needs more, because an excluded company disappears from view: dated, current,
uncontested text from the company's own site, or a person's decision (`proves`). Everything weaker is a hint: it leaves
the criterion open and says what to check, and several hints never add up to a negative.

Reads no clock, network, database or model.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from app.discovery.normalize import normalize_city, same_town
from app.research.facts import CONTESTED, CURRENT, ESTIMATED, EXPIRED, MANUAL, SINGLE_SITE, SITE_HEADCOUNT, UNDATED, USABLE, VERIFIED, Fact
from app.research.scoring_config import ESTIMATED_FIT, EXCLUDED, ICP_MATCH, NEEDS_RESEARCH

INDUSTRY, LOCATION, IDENTITY, HEADCOUNT, STATUS, RECORD = "industry", "location", "identity", "headcount", "company_status", "record"
CANTEEN = "canteen"
LABELS = {INDUSTRY: "Industry", LOCATION: "Location", IDENTITY: "Identity", HEADCOUNT: "Site headcount", STATUS: "Company status", RECORD: "Company record", CANTEEN: "Canteen situation"}
CONFIRMED, OPEN, NEGATIVE = "confirmed", "open", "negative"
_DATED_BY = frozenset({"text", "published", "posted"})
_GERMANY = frozenset({"germany", "deutschland", "de"})
STATUS_WORDS = {"closed": "closed", "insolvent": "insolvent", "moved_away": "moved away"}


@dataclass(frozen=True)
class LiveSite:
    town: str
    postcode: str | None = None
    street: str | None = None
    inside: bool | None = None  # of the search radius, None if its position is not known
    verified: bool = False  # the address is

    def is_at(self, place: Mapping[str, object]) -> bool:
        return (self.town, self.postcode, self.street) == (place.get("town"), place.get("postcode"), place.get("street"))


@dataclass(frozen=True)
class Known:
    """What the live evaluation says about one criterion."""

    state: str
    text: str


@dataclass(frozen=True)
class Profile:
    """What the live records contribute to a score. Plain data, so that a score can be calculated again anywhere."""

    name: str
    city: str
    country: str
    minimum: int
    sites: tuple[LiveSite, ...]
    industry: Known
    location: Known
    identity: Known
    personas: frozenset[str] = frozenset()  # those the campaign looks for
    blocked: tuple[str, ...] = ()  # why the record itself is doubtful, for example simulated data
    notes: tuple[str, ...] = ()
    pages_read: int = 0

    @property
    def inside(self) -> tuple[LiveSite, ...]:
        return tuple(s for s in self.sites if s.inside)

    def is_here(self, town: object) -> bool:
        """Whether a statement about this town concerns a suitable site. Without a town nothing speaks against it."""
        return not town or any(same_place(str(town), t) for t in (self.city, *(s.town for s in self.inside)))


@dataclass(frozen=True)
class Hint:
    text: str
    evidence: Mapping[str, object] | None = None


@dataclass(frozen=True)
class Criterion:
    key: str
    state: str
    text: str
    evidence: tuple[Mapping[str, object], ...] = ()
    hints: tuple[Hint, ...] = ()
    estimated: bool = False


@dataclass(frozen=True)
class Standing:
    state: str
    criteria: tuple[Criterion, ...] = field(default=())

    def of(self, state: str) -> list[Criterion]:
        return [c for c in self.criteria if c.state == state]


def same_place(a: str, b: str) -> bool:
    return same_town(a, b) or normalize_city(a) == normalize_city(b)


def supporting(fact: Fact) -> list[Mapping[str, object]]:
    return [i for i in fact.details.get("evidence") or () if i["role"] in ("supports", "conflicts")]


def proves(fact: Fact, item: Mapping[str, object]) -> bool:
    """The evidence rule: whether this statement is strong enough to rule a company out."""
    if fact.contested or item["role"] != "supports" or fact.details.get("machine_readable"):
        return False
    if item["quality"] == MANUAL:
        return item["state"] in USABLE
    return item["quality"] == "official" and item["state"] == CURRENT and bool(item.get("date")) and item.get("date_basis") in _DATED_BY and bool(item.get("quotation"))


def judge(facts: Sequence[Fact], profile: Profile) -> Standing:
    criteria = [
        _industry(facts, profile), _from_live(LOCATION, profile.location), _from_live(IDENTITY, profile.identity), _headcount(facts, profile), *_status(facts), *_canteen(facts),
        *(Criterion(RECORD, OPEN, text) for text in profile.blocked)]
    if any(c.state == NEGATIVE for c in criteria):
        state = EXCLUDED
    elif any(c.state == OPEN for c in criteria):
        state = NEEDS_RESEARCH
    else:
        state = ESTIMATED_FIT if any(c.estimated for c in criteria) else ICP_MATCH
    return Standing(state, tuple(criteria))


# ------------------------------------------------------------------ criteria the live records decide
def _from_live(key: str, known: Known) -> Criterion:
    """A live negative rests on coordinates or map tags, never on text that meets the evidence rule."""
    if known.state == NEGATIVE:
        return Criterion(key, OPEN, f"{known.text}. This has to be confirmed by a person.", hints=(Hint(known.text),))
    return Criterion(key, known.state, known.text)


def _industry(facts: Sequence[Fact], profile: Profile) -> Criterion:
    known = profile.industry
    if known.state != NEGATIVE:
        return _from_live(INDUSTRY, known)
    items = [(f, i) for f in facts if f.field == INDUSTRY for i in supporting(f)]
    if proof := tuple(i for f, i in items if proves(f, i)):
        return Criterion(INDUSTRY, NEGATIVE, known.text, proof)
    hints = tuple(Hint(known.text, i) for _, i in items) or (Hint(known.text),)
    return Criterion(INDUSTRY, OPEN, f"{known.text}. This rests on a source that does not decide alone.", hints=hints)


def _status(facts: Sequence[Fact]) -> Iterator[Criterion]:
    for fact in facts:
        if fact.field != STATUS:
            continue
        words = STATUS_WORDS.get(str(fact.value), str(fact.value))
        items = supporting(fact)
        if proof := tuple(i for i in items if proves(fact, i)):
            yield Criterion(STATUS, NEGATIVE, f"The company is {words}", proof)
        else:
            yield Criterion(STATUS, OPEN, f"A statement says the company is {words}, but it is {_weakness(fact)}",
                            hints=tuple(Hint(f"Possibly {words}. Please check.", i) for i in items))


def _canteen(facts: Sequence[Fact]) -> Iterator[Criterion]:
    """The assignment asks for companies without a canteen or unhappy with lunch. Only a canteen the company itself (or a
    person) names keeps it from being a match. An unknown lunch situation stays unknown and blocks nothing."""
    meals = {str(f.value): f for f in facts if f.field == "meals" and not f.contested and f.state != EXPIRED}
    fact = meals.get("canteen")
    if fact is None or "dissatisfaction" in meals or "no_canteen" in meals:
        return
    if proof := tuple(i for i in supporting(fact) if i["role"] == "supports" and i["quality"] in ("official", MANUAL)):
        yield Criterion(CANTEEN, OPEN, "The company has an in-house canteen and no dissatisfaction with it is known", proof)


def _weakness(fact: Fact) -> str:
    if fact.contested:
        return "contradicted: " + str(fact.details.get("contradiction") or "different statements exist")
    if fact.details.get("machine_readable"):
        return "only in the markup of the page"
    if fact.state != CURRENT:
        return {UNDATED: "undated", "undated_live": "undated"}.get(fact.state, fact.state)
    return "not from the company's own site"


# ------------------------------------------------------------------ the site headcount
def site_facts(facts: Sequence[Fact], profile: Profile) -> list[tuple[LiveSite, Fact]]:
    """The headcount of every known site inside the radius."""
    return [(s, f) for s in profile.inside for f in facts if f.field == SITE_HEADCOUNT and s.is_at(f.details["site"])]


def _headcount(facts: Sequence[Fact], profile: Profile) -> Criterion:
    minimum = profile.minimum
    known = site_facts(facts, profile)
    enough = [(s, f) for s, f in known if s.verified and f.details["label"] in (VERIFIED, ESTIMATED) and int(f.details["low"]) >= minimum]
    counts = [f for f in facts if f.field == "employee_count"]
    small = [(f, i) for f in counts for i in supporting(f) if (upper := _upper(i)) is not None and upper < minimum]
    negative = _too_small(facts, counts, small, profile)
    hints = tuple(Hint(f"Possibly too small: {i['value']} people are stated for {scope_words(f)} ({_weakness_of(f, i)}). Please check.", i) for f, i in small)
    # A part that is larger than its whole shows that one of both numbers is wrong.
    large = [f for f in counts if f.state != EXPIRED and not f.details.get("machine_readable") and int(f.details["low"]) >= minimum]
    if negative and (enough or all(any(_part_of(g, f, profile) for g in large) for f, _ in negative)):
        return Criterion(HEADCOUNT, OPEN, "The published headcounts contradict each other about the minimum", hints=hints)
    if enough:
        site, best = max(enough, key=lambda x: (x[1].details["label"] == VERIFIED, int(x[1].details["low"]), x[0].street or "", x[0].postcode or ""))
        estimated = best.details["label"] == ESTIMATED
        text = f"{_people(best)} at the site in {site.town}" + (", based on an estimate" if estimated else "")
        return Criterion(HEADCOUNT, CONFIRMED, text, tuple(supporting(best)), hints, estimated)
    if negative:
        text = "; ".join(dict.fromkeys(f"{i['value']} people are stated for {scope_words(f)}" for f, i in negative))
        return Criterion(HEADCOUNT, NEGATIVE, f"{text}. The minimum is {minimum}", tuple(i for _, i in negative))
    return Criterion(HEADCOUNT, OPEN, _open_headcount(known, counts, profile), hints=hints)


def _upper(item: Mapping[str, object]) -> int | None:
    """The highest number a statement allows. Markup may give a range such as "10-49"."""
    numbers = [int(n) for n in re.findall(r"\d+", str(item["value"]))]
    return int(item["high"]) if item.get("high") is not None else max(numbers, default=None)


def _people(fact: Fact) -> str:
    low, high = fact.details["low"], fact.details["high"]
    return f"{fact.value} people" if low == high or fact.details["label"] == VERIFIED else f"{low} to {high} people"


def scope_words(fact: Fact) -> str:
    scope = fact.details.get("scope")
    place = fact.details.get("town") or fact.details.get("place")
    return {"global": "the company worldwide", "germany": "Germany"}.get(str(scope)) or (f"{place}" if place and scope in ("location", "regional") else "the company")


def _weakness_of(fact: Fact, item: Mapping[str, object]) -> str:
    if fact.contested:
        return "contested"
    if fact.details.get("machine_readable"):
        return "markup of the page, undated"
    return f"{str(item['state']).replace('_', ' ')}{', ' + str(item['date']) if item.get('date') else ''}, {item['quality']}"


def _open_headcount(known: Sequence[tuple[LiveSite, Fact]], counts: Sequence[Fact], profile: Profile) -> str:
    minimum = profile.minimum
    stated = [(s, f) for s, f in known if f.details.get("low") is not None or f.contested]
    if any(f.contested for _, f in stated):
        return "Different headcounts are stated for the site"
    for site, fact in stated:
        low, high = int(fact.details["low"]), int(fact.details["high"])
        if low >= minimum and not site.verified and fact.usable:
            return f"{_people(fact)} are stated for {site.town}, but the address of the site is not confirmed"
        if low < minimum <= high:
            return f"The headcount of the site in {site.town} lies between {low} and {high}, so it is open whether it reaches {minimum}"
        if low >= minimum:
            return f"{_people(fact)} are stated for {site.town}, but the statement is {'undated' if fact.state == UNDATED else 'uncertain'}"
    if any(int(f.details["high"]) < minimum for _, f in stated):
        return f"A headcount below {minimum} is stated, but the evidence does not decide it for every site"
    wide = [f for f in counts if f.usable and f.details.get("scope") != "location" and int(f.details["high"]) >= minimum]
    if wide:
        f = min(wide, key=lambda f: (int(f.details["high"]), str(f.value)))
        return f"{f.value} people are stated for {scope_words(f)}. How many work at the site is not stated"
    return "The site headcount is unknown"


def _too_small(facts: Sequence[Fact], counts: Sequence[Fact], small: Sequence[tuple[Fact, Mapping[str, object]]], profile: Profile) -> list[tuple[Fact, Mapping[str, object]]]:
    """The statements that rule the company out by its size. Empty if they leave a suitable site possible."""
    proven = [(f, i) for f, i in small if proves(f, i)]
    larger = any(f.state != EXPIRED and not f.details.get("machine_readable") and f.details["scope"] != "location" and int(f.details["low"]) >= profile.minimum for f in counts)
    whole = [(f, i) for f, i in proven if _includes_every_site(f, facts, profile, larger)]
    if whole:
        return whole
    # Site by site: every site inside the radius is too small, and no other site can exist.
    if not profile.inside or any(s.inside is None for s in profile.sites) or not _list_is_complete(facts, profile):
        return []
    used: list[tuple[Fact, Mapping[str, object]]] = []
    for n, site in enumerate(profile.inside):
        if any(same_town(site.town, other.town) for other in profile.inside[n + 1:]):
            return []  # "20 people in Musterstadt" does not say which of two addresses there it means
        here = [(f, i) for f, i in proven if f.details["scope"] == "location" and same_town(str(f.details.get("town")), site.town)]
        if not here:
            return []
        used += [x for x in here if x not in used]
    return used


def _part_of(part: Fact, whole: Fact, profile: Profile) -> bool:
    """Whether the people of one count are among those of the other."""
    inner, outer = part.details["scope"], whole.details["scope"]
    if outer == "global":
        return True
    here = inner == "regional" or inner == "location" and profile.is_here(part.details.get("town"))
    return here and (outer in ("germany", "unspecified") or outer == "regional" and inner == "location")


def _includes_every_site(fact: Fact, facts: Sequence[Fact], profile: Profile, larger: bool) -> bool:
    scope = fact.details["scope"]
    if scope == "global":
        return True
    if scope == "germany":
        return profile.country.strip().lower() in _GERMANY
    if scope == "regional":
        return bool(fact.details.get("place")) and same_place(str(fact.details["place"]), profile.city)
    # "We are 30 people" does not say whether it means the whole company once there are several sites.
    return scope == "unspecified" and not larger and not _has_several_sites(facts, profile)


def _has_several_sites(facts: Sequence[Fact], profile: Profile) -> bool:
    towns = [s.town for s in profile.sites]
    towns += [str(f.details["town"]) for f in facts if f.field in ("location", "employee_count") and f.state != EXPIRED and f.details.get("town")]
    listed = any(f.field == "site_list" and f.state != EXPIRED and f.details.get("kind") != SINGLE_SITE for f in facts)
    return listed or len(profile.sites) > 1 or any(not same_place(towns[0], t) for t in towns[1:])


def _list_is_complete(facts: Sequence[Fact], profile: Profile) -> bool:
    """The company lists all its sites, and each of them is a known one. A town nobody has placed could lie inside."""
    listed = next((f for f in facts if f.field == "site_list"), None)
    if listed is None or listed.state not in (CURRENT, "undated_live") or listed.state == CONTESTED:
        return False
    towns = [str(t) for t in (*(listed.details.get("towns") or ()), *(listed.details.get("named_towns") or ()))]
    if listed.details.get("kind") == SINGLE_SITE and len(profile.sites) != 1:
        return False
    return (bool(towns) or listed.details.get("kind") == SINGLE_SITE) and all(any(same_place(t, s.town) for s in profile.sites) for t in towns)
