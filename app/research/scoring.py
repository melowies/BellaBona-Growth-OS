"""The points of one company, from its facts, the rules and a profile of the live record. No AI gives points.

Every point belongs to a fact with a quotation. A fact, a quotation or an event earns points once: where two components
or two signals would use the same one, the choice with the highest total counts. Unknown earns nothing and stays visible
as points that are still possible. The same input gives the same result in any order.

Reads no clock, network, database or model.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction

from app.research import phrases
from app.research.dates import last_day
from app.research.facts import AGEING, CURRENT, ESTIMATED, EXPIRED, UNDATED, UNDATED_LIVE, UPCOMING, VERIFIED, Fact, best_state
from app.research.prospects import CONFIRMED, INDUSTRY, Profile, Standing, judge, same_place, site_facts, supporting
from app.research.scoring_config import (
    ATTRACTIVENESS, BENEFITS, CANTEEN, COMPONENTS, EVIDENCE, ON_SITE, PEOPLE, RANKABLE, SIGNALS, ScoringRules, exact,
)

_VALID = frozenset({CURRENT, AGEING, UNDATED_LIVE, UNDATED})
_FRESH_EVENT = frozenset({CURRENT, AGEING, UPCOMING})  # an undated event may be years old
_REMOTE = "fully_remote"
# A sales job "for NRW West" is advertised by this company but says nothing about its site here.
_OTHER_REGION = re.compile(r"\b(?:NRW|Nordrhein-Westfalen|Rheinland|Westfalen|Ruhrgebiet|Norddeutschland|Ostdeutschland|DACH-Nord)\b|\b(?:Region|Gebiet)\s+(?:Nord|West|Ost)\b", re.IGNORECASE)


def other_region(quotations: Sequence[str]) -> str | None:
    """The region an advertisement names, if every one of its quotations places the job elsewhere."""
    found = [_OTHER_REGION.search(q) for q in quotations]
    return found[0].group(0) if found and all(found) else None


VACANCIES = "vacancies"
ZERO, ONE = Fraction(0), Fraction(1)


@dataclass(frozen=True)
class Candidate:
    """A fact that can earn points."""

    component: str
    kind: str  # of facts of one kind only the best counts, except among benefits
    share: Fraction
    quality: Fraction
    fact: Fact
    quotations: frozenset[str]
    told: frozenset[str]  # every quotation of the fact, also if only a part of them is used here
    town: str = ""
    day: date | None = None  # of the event

    @property
    def order(self) -> tuple[object, ...]:
        return self.component, sorted(self.quotations), self.kind, str(self.fact.value), self.fact.finding_ids


@dataclass(frozen=True)
class Counted:
    """What a fact earned: its share of the component after every cap."""

    candidate: Candidate
    share: Fraction


@dataclass(frozen=True)
class Score:
    state: str
    total: float
    possible: float
    level: str | None  # only for companies that may be ranked
    components: dict[str, dict[str, object]]
    missing: list[dict[str, object]]
    notes: list[dict[str, object]]
    criteria: list[dict[str, object]]
    explanation: dict[str, object]


def rounded(value: Fraction) -> Fraction:
    """To one decimal, half up."""
    return Fraction((value * 10 + Fraction(1, 2)).__floor__(), 10)


def calculate(facts: Iterable[Fact], profile: Profile, rules: ScoringRules) -> Score:
    facts = sorted(facts, key=lambda f: (f.field, str(f.value), f.state, f.finding_ids, repr(sorted((str(i["quotation"]), str(i["url"])) for i in supporting(f)))))
    standing = judge(facts, profile)
    return _Calculation(facts, profile, rules, standing).score()


class _Calculation:
    def __init__(self, facts: Sequence[Fact], profile: Profile, rules: ScoringRules, standing: Standing) -> None:
        self.facts, self.profile, self.rules, self.standing = facts, profile, rules, standing
        self.notes: list[dict[str, object]] = []
        self.reach: dict[str, Fraction] = {}  # the best share a component can still get
        self.known: dict[str, bool] = {}
        self.candidates = [*self._attractiveness(), *self._on_site(), *self._canteen(), *self._benefits(), *self._people(), *self._signals()]
        self.parts: dict[int, Fact] = {}  # facts that rest on a part of their evidence only
        self.candidates += [v for c in self.candidates for v in self._in_part(c)]

    # ---------------------------------------------------------------- helpers
    def _valid(self, field: str) -> list[Fact]:
        return [f for f in self.facts if f.field == field and f.state in _VALID]

    def _note(self, key: str, text: str, fact: Fact | None = None) -> None:
        note = {"key": key, "text": text, "evidence": [_evidence(i) for i in supporting(fact)] if fact else []}
        if note not in self.notes:
            self.notes.append(note)

    def _quality(self, fact: Fact) -> Fraction:
        """Source times freshness of the best statement. An estimate needs all its inputs, so the weakest one decides."""
        config = self.rules.file.evidence
        best: dict[str, Fraction] = {}
        for item in supporting(fact):
            if item["state"] in config.freshness:
                value = exact(config.source[item["quality"]]) * exact(config.freshness[item["state"]])
                field = str(item.get("field") or fact.field)
                best[field] = max(best.get(field, ZERO), value)
        value = min(best.values(), default=ZERO)
        return value * exact(config.estimate) if fact.details.get("label") == ESTIMATED else value

    def _candidate(self, component: str, kind: str, share: Fraction, fact: Fact, **event: object) -> Candidate:
        quotations = frozenset(q for i in supporting(fact) if (q := " ".join(str(i["quotation"]).lower().split())))
        return Candidate(component, kind, share, self._quality(fact), fact, quotations, **{"told": quotations, **event})

    def _in_part(self, c: Candidate) -> Iterator[Candidate]:
        """The same fact resting only on quotations that nothing else could use, or on a single shared one. A page that
        repeats a statement in a sentence that also proves something else must not cost points."""
        if c.component == PEOPLE or c.fact.details.get("label") == ESTIMATED:  # the share depends on all the evidence
            return
        shared = c.quotations & {q for o in self.candidates if o.component != c.component for q in o.quotations}
        for part in (c.quotations - shared, *(frozenset({q}) for q in sorted(shared))):
            if not part or part == c.quotations:
                continue
            items = [i for i in supporting(c.fact) if " ".join(str(i["quotation"]).lower().split()) in part]
            if c.component == SIGNALS and not any(i["state"] in _FRESH_EVENT and i.get("date") for i in items):
                continue
            fact = replace(c.fact, state=best_state(str(i["state"]) for i in items), finding_ids=tuple(sorted({int(i["id"]) for i in items if not i.get("live")})),
                           details={**c.fact.details, "evidence": items})
            self.parts[id(fact)] = c.fact
            yield self._candidate(c.component, c.kind, c.share, fact, town=c.town, day=c.day, told=c.told)

    # ------------------------------------------------------------- components
    def _attractiveness(self) -> Iterator[Candidate]:
        config = self.rules.file.attractiveness
        shares = {"high": exact(config.industry.high), "medium": exact(config.industry.medium)}
        confirmed = any(c.key == INDUSTRY and c.state == CONFIRMED for c in self.standing.criteria)
        industry = next((f for f in self._valid("industry") if confirmed and f.details.get("live_confidence") in shares), None)
        reach = max(shares.values())
        if industry is not None:
            reach = shares[str(industry.details["live_confidence"])]
            yield self._candidate(ATTRACTIVENESS, "industry", reach, industry)
        types = self._valid("work_type")
        on_site = [f for f in types if f.value in config.on_site_work]
        yield from (self._candidate(ATTRACTIVENESS, "work_type", exact(config.work_type), f) for f in on_site)
        remote = next((f for f in types if f.value == _REMOTE), None)
        self.known["industry"], self.known["work_type"] = industry is not None, bool(on_site or remote)
        self.reach["industry"], self.reach["work_type"] = reach, ZERO if remote else exact(config.work_type)
        self.reach[ATTRACTIVENESS] = self.reach["industry"] + self.reach["work_type"]
        self.remote = remote

    def _size_share(self, people: int) -> Fraction:
        return self.rules.size_share(people) if people >= self.profile.minimum else ZERO

    def _on_site(self) -> Iterator[Candidate]:
        if self.remote is not None:
            self.known[ON_SITE], self.reach[ON_SITE] = True, ZERO
            self._note("fully_remote", "The company says that everybody works remotely, so nobody is on site for lunch", self.remote)
            return
        sites = site_facts(self.facts, self.profile)
        # A site nobody has placed yet may turn out to be a suitable one.
        reach = [ONE] if not sites or any(s.inside is None for s in self.profile.sites) else []
        found: list[Candidate] = []
        for site, fact in sites:
            d = fact.details
            if d["label"] in (VERIFIED, ESTIMATED):
                share = self._size_share(int(d["low"]))
                found.append(self._candidate(ON_SITE, "site", share, fact))
                open_range = d["label"] == ESTIMATED or int(d["low"]) < self.profile.minimum
                reach.append(self._size_share(int(d["high"])) if open_range else share)
            else:  # only a count that includes the site limits it; a doubtful number may be wrong in either direction
                reach.append(self._size_share(int(d["high"])) if d.get("method") == "upper_bound" else ONE)
        self.reach[ON_SITE], self.known[ON_SITE] = max(reach), bool(found)
        if found:
            # The best one counts. The others are offered too, in case its quotation earns more in another component.
            best = max(found, key=lambda c: (c.share, c.quality, c.order))
            yield from (c for c in found if c.share)
            d = best.fact.details
            if d["label"] == ESTIMATED:
                number = d["low"] if d["low"] == d["high"] else f"{d['low']} to {d['high']}"
                self._note("estimate", f"The site headcount is an estimate ({number} people). {' '.join(map(str, d['assumptions']))}".strip(), best.fact)
            if len(found) > 1:
                self._note("several_sites", f"{len(found)} sites have a headcount; only one of them counts")

    def _canteen(self) -> Iterator[Candidate]:
        """The first arrangement of the list decides. Of several with the same share, the best documented one counts."""
        meals = {str(f.value): f for f in self._valid("meals")}
        known = [(m.kind, exact(m.share)) for m in self.rules.file.canteen if m.kind in meals]
        for f in self.facts:
            if f.field == "meals" and f.contested:
                self._note("canteen_contested", f"Sources disagree about lunch: {phrases.meal(str(f.value))}. {str(f.details.get('contradiction') or '').capitalize()}".strip(), f)
        self.known[CANTEEN], self.reach[CANTEEN] = bool(known), known[0][1] if known else ONE
        if not known:
            return
        share = known[0][1]
        equal = [self._candidate(CANTEEN, "meals", share, meals[kind]) for kind, s in known if s == share]
        decides = max(equal, key=lambda c: (c.quality, -[k for k, _ in known].index(str(c.fact.value))))
        if share:
            yield from equal
        for kind, _ in known:
            if kind == "canteen" or kind != decides.fact.value:
                self._note("in_house_canteen" if kind == "canteen" else "meals", f"Also known about lunch: {phrases.meal(kind)}" if kind != "canteen" else phrases.IN_HOUSE_CANTEEN, meals[kind])

    def _benefits(self) -> Iterator[Candidate]:
        config = self.rules.file.benefits
        self.reach[BENEFITS] = max(exact(config.meal_subsidy), exact(config.most))
        found = [self._candidate(BENEFITS, "subsidy", exact(config.meal_subsidy), f) for f in self._valid("meals") if f.value == "subsidy"]
        found += [self._candidate(BENEFITS, "category", exact(config.per_category), f) for f in self._valid("benefit") if f.value in phrases.BENEFITS]
        self.known[BENEFITS] = bool(found)
        yield from found

    def _people(self) -> Iterator[Candidate]:
        config = self.rules.file.people
        self.reach[PEOPLE] = max((exact(s) for k, s in config.personas.items() if k in self.profile.personas), default=exact(config.other_manager))
        found = []
        for f in self._valid("decision_maker"):
            persona = f.details.get("persona")
            share = exact(config.personas[persona]) if persona in self.profile.personas and persona in config.personas else exact(config.other_manager)
            if persona == "ceo_managing_director" and share and only_in_imprint(f):
                share = min(share, exact(config.director_from_imprint_only))
            found.append(self._candidate(PEOPLE, "person", share, f))
        self.known[PEOPLE] = bool(found)
        yield from found

    def _signals(self) -> Iterator[Candidate]:
        config = self.rules.file.signals
        self.reach[SIGNALS] = ONE
        found = []
        for f in self.facts:
            vacancy = f.field == "hiring" and f.details.get("kind") != "no_vacancies" or f.field == "buying_signal" and f.value == "relevant_vacancy"
            if not vacancy and f.field != "buying_signal":
                continue
            town = f.details.get("place") if f.field == "hiring" else f.details.get("town")
            what = phrases.signal(f)
            if f.state not in _FRESH_EVENT or not f.details.get("date"):
                if not vacancy:
                    reason = "sources disagree about it" if f.contested else "it is too old" if f.state == EXPIRED else "it has no date and may be years old"
                    self._note("signal_not_counted", f"{what} earns no points, because {reason}", f)
                continue
            if vacancy and (region := other_region([str(i["quotation"]) for i in supporting(f)])):
                self._note("signal_elsewhere", f"{what} earns no points, because the advertisement is for another region ({region})", f)
                continue
            if f.value not in config.whole_company and not self.profile.is_here(town):
                self._note("signal_elsewhere", f"{what} earns no points, because {town} is not known as a site in the search area", f)
                continue
            share = exact(config.vacancies) if vacancy else exact(config.shares[str(f.value)])
            # The day a vacancy was seen is the day of our visit, not of an event.
            day = None if f.details.get("date_basis") == "observed" else last_day(str(f.details["date"]))
            found.append(self._candidate(SIGNALS, VACANCIES if vacancy else str(f.value), share, f, town=str(town or ""), day=day))
        self.known[SIGNALS] = bool(found)
        yield from found

    # -------------------------------------------------------------- the choice
    def _collide(self, a: Candidate, b: Candidate) -> bool:
        """Whether both would earn points for the same thing. Checked pair by pair, never as a chain."""
        if a.component != b.component:
            return bool(a.quotations & b.quotations)
        if a.kind == "category":  # one benefit, with all its evidence or a part of it
            return b.kind == "category" and a.fact.value == b.fact.value
        if a.component != SIGNALS or a.kind == b.kind:  # within one component a cap or "the best one" decides
            return False
        same_event = a.town and b.town and a.day and b.day and same_place(a.town, b.town) and abs((a.day - b.day).days) <= self.rules.file.signals.same_event_days
        return bool(a.told & b.told) or bool(same_event)

    def _worth(self, component: str, share: Fraction, quality: Fraction) -> Fraction:
        return self.rules.points[component] * share * (1 + self.rules.evidence_factor * quality)

    def _count(self, chosen: Sequence[Candidate]) -> list[Counted]:
        """Which of the chosen facts count, and with how much after the caps."""
        out: list[Counted] = []
        rank = lambda c: (-c.share, -c.quality, c.order)  # noqa: E731
        for component in COMPONENTS:
            best: dict[str, Candidate] = {}
            mine = sorted((c for c in chosen if c.component == component), key=rank)
            for c in mine:
                best.setdefault(c.kind, c)
            if component == BENEFITS:
                categories = self._fill(sorted((c for c in mine if c.kind == "category"), key=lambda c: (-c.quality, c.order)), exact(self.rules.file.benefits.most))
                subsidy = [Counted(best["subsidy"], best["subsidy"].share)] if "subsidy" in best else []
                out += max((subsidy, categories), key=lambda counted: sum((self._worth(BENEFITS, x.share, x.candidate.quality) for x in counted), ZERO))
            else:
                out += self._fill(sorted(best.values(), key=lambda c: (-c.quality, -c.share, c.order)), ONE)
        return out

    @staticmethod
    def _fill(candidates: Iterable[Candidate], cap: Fraction) -> list[Counted]:
        out, left = [], cap
        for c in candidates:
            share = min(c.share, left)
            if share > 0:
                out.append(Counted(c, share))
                left -= share
        return out

    def _choose(self) -> list[Counted]:
        """The best of all sets in which nothing collides. More facts never lower a set, so only complete sets are tried."""
        nodes = sorted(self.candidates, key=lambda c: c.order)
        rivals = {n: {m for m, b in enumerate(nodes) if m != n and self._collide(a, b)} for n, a in enumerate(nodes)}
        for n, a in enumerate(nodes):  # a fact is no use if an equal one of its kind is at least as good and collides with less
            for m, b in enumerate(nodes):
                if (n in rivals and m in rivals and m != n and (a.component, a.kind) == (b.component, b.kind) and (a.kind != "category" or a.fact.value == b.fact.value)
                        and b.share >= a.share and b.quality >= a.quality and rivals[m] - {n} <= rivals[n] - {m}
                        and ((b.share, b.quality) != (a.share, a.quality) or rivals[m] - {n} < rivals[n] - {m} or m < n)):
                    for other in rivals.pop(n):
                        rivals[other].discard(n)
                    break
        free = [nodes[n] for n in rivals if not rivals[n]]
        best: tuple[Fraction, list[list[str]], list[Counted]] | None = None
        for chosen in _complete_sets({n: r for n, r in rivals.items() if r}):
            counted = self._count([*free, *(nodes[n] for n in chosen)])
            value = sum((self._worth(x.candidate.component, x.share, x.candidate.quality) for x in counted), ZERO)
            quotations = sorted(sorted(x.candidate.quotations) for x in counted)
            if best is None or value > best[0] or value == best[0] and quotations < best[1]:
                best = value, quotations, counted
        return best[2] if best else []

    # -------------------------------------------------------------- the result
    def score(self) -> Score:
        counted = self._choose()
        points = self.rules.points
        earned = {k: sum((points[k] * x.share for x in counted if x.candidate.component == k), ZERO) for k in COMPONENTS}
        earned[EVIDENCE] = self.rules.evidence_factor * sum((points[x.candidate.component] * x.share * x.candidate.quality for x in counted), ZERO)
        now = {k: rounded(v) for k, v in earned.items()}
        self._close(counted)
        best = {k: max(rounded(points[k] * min(ONE, self.reach[k])), now[k]) for k in COMPONENTS if k != EVIDENCE}
        reachable = sum(best.values(), ZERO)
        best[EVIDENCE] = rounded(self.rules.evidence_factor * reachable)
        total, possible = sum(now.values(), ZERO), sum(best.values(), ZERO)
        self._describe_choice(counted)
        components: dict[str, dict[str, object]] = {}
        for key in COMPONENTS:
            facts = [{
                "field": x.candidate.fact.field, "value": x.candidate.fact.value, "text": phrases.fact(x.candidate.fact), "share": _number(x.share, 4),
                "points": _number(points[key] * x.share, 4), "quality": _number(x.candidate.quality, 4), "state": x.candidate.fact.state,
                "finding_ids": list(x.candidate.fact.finding_ids), "evidence": [_evidence(i) for i in supporting(x.candidate.fact)],
            } for x in counted if x.candidate.component == key]
            components[key] = {
                "label": self.rules.file.components[key].label, "points": float(now[key]), "maximum": float(rounded(points[key])), "reachable": float(best[key]), "facts": facts}
        missing = self._missing({k: best[k] - now[k] for k in best})
        level = self.rules.base.tier_for(float(total)) if self.standing.state in RANKABLE else None
        criteria = [{"key": c.key, "label": phrases.criterion(c.key), "state": c.state, "text": c.text, "evidence": [_evidence(i) for i in c.evidence],
                     "hints": [{"text": h.text, "evidence": _evidence(h.evidence) if h.evidence else None} for h in c.hints]} for c in self.standing.criteria]
        for text in self.profile.notes:
            self._note("record", text)
        notes = sorted(self.notes, key=lambda n: (phrases.NOTE_ORDER.get(str(n["key"]), 99), str(n["text"])))
        explanation = phrases.explain(
            self.standing, components, missing, notes, float(total), level, reasons=self.rules.file.explanation.reasons,
            unknown_from=self.rules.file.explanation.unknown_from_points)
        return Score(self.standing.state, float(total), float(possible), level, components, missing, notes, criteria, explanation)

    def _close(self, counted: Sequence[Counted]) -> None:
        """What is known and earns nothing here, because its quotation counts elsewhere, is not open either."""
        kinds = {(x.candidate.component, x.candidate.kind) for x in counted}
        for part in ("industry", "work_type"):
            if self.known[part] and (ATTRACTIVENESS, part) not in kinds:
                self.reach[part] = ZERO
        self.reach[ATTRACTIVENESS] = self.reach["industry"] + self.reach["work_type"]
        if self.known[CANTEEN] and (CANTEEN, "meals") not in kinds:
            self.reach[CANTEEN] = ZERO

    def _describe_choice(self, counted: Sequence[Counted]) -> None:
        used = {id(self.parts.get(id(x.candidate.fact), x.candidate.fact)) for x in counted}
        undated = [x.candidate.fact for x in counted if x.candidate.fact.state in (UNDATED, UNDATED_LIVE)]
        if undated:
            self.notes.append({"key": "undated", "text": f"Taken from undated pages: {'; '.join(sorted(map(phrases.fact, undated)))}",
                               "evidence": [_evidence(i) for f in undated for i in supporting(f)]})
        for x in counted:
            c, f = x.candidate, x.candidate.fact
            if f.state == AGEING:
                dates = sorted({str(i["date"]) for i in supporting(f) if i.get("date") and i["state"] == AGEING})
                self._note("ageing", f"{phrases.fact(f)}: the statement is ageing{' (' + ', '.join(dates) + ')' if dates else ''}", f)
            if c.component == PEOPLE:
                self._note("role", phrases.ROLE + (" The name is known only from the imprint." if f.details.get("persona") == "ceo_managing_director" and only_in_imprint(f) else ""), f)
        for c in self.candidates:
            if c.component == SIGNALS and id(c.fact) not in used and id(c.fact) not in self.parts:
                rival = next((x.candidate for x in counted if self._collide(c, x.candidate)), None)
                if rival is not None:
                    self._note("same_event", f"{phrases.signal(c.fact)} is not counted again, because it belongs to: {phrases.fact(rival.fact)}", c.fact)

    def _missing(self, gaps: Mapping[str, Fraction]) -> list[dict[str, object]]:
        """What could still add points, the largest first."""
        pages = self.profile.pages_read
        out = []
        for key in COMPONENTS:
            gap = gaps[key]
            if key == EVIDENCE or gap <= 0:
                continue
            parts = [(key, gap)]
            if key == ATTRACTIVENESS:
                parts = [(k, min(gap, rounded(self.rules.points[key] * self.reach[k]))) for k in ("industry", "work_type") if not self.known[k]]
            for item, up_to in parts:
                if up_to > 0:
                    known = self.known.get(item, False)
                    out.append({"component": key, "item": item, "label": phrases.OPEN_ITEMS[item], "up_to": float(up_to), "known_in_part": known,
                                "text": phrases.open_item(item, float(up_to), pages, known=known), "where": phrases.WHERE[item]})
        return sorted(out, key=lambda m: (-m["up_to"], m["item"]))


def only_in_imprint(fact: Fact) -> bool:
    return all(i.get("kind") == "imprint" for i in supporting(fact))


def _complete_sets(rivals: Mapping[int, set[int]]) -> Iterator[tuple[int, ...]]:
    """All sets without two rivals to which nothing can be added (Bron and Kerbosch, with a pivot)."""
    friends = {n: set(rivals) - r - {n} for n, r in rivals.items()}

    def grow(chosen: tuple[int, ...], possible: set[int], done: set[int]) -> Iterator[tuple[int, ...]]:
        if not possible and not done:
            yield chosen
            return
        pivot = max(sorted(possible | done), key=lambda n: len(friends[n] & possible))
        for n in sorted(possible - friends[pivot]):
            yield from grow((*chosen, n), possible & friends[n], done & friends[n])
            possible = possible - {n}
            done = done | {n}

    yield from grow((), set(rivals), set())


def _number(value: Fraction, digits: int) -> float:
    return round(float(value), digits)


def _evidence(item: Mapping[str, object]) -> dict[str, object]:
    """Enough to show the source without the finding, whose number changes when the pages are read again. The day the page
    was last seen is left out, because it would change every stored score."""
    return {k: item[k] for k in ("id", "live", "field", "value", "quotation", "url", "page", "kind", "quality", "date", "date_basis", "state") if item.get(k) is not None}

