"""The words of a score: templates filled from facts, never written by AI. Every number in them is part of the breakdown."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.research.facts import ESTIMATED, MANUAL, SITE_HEADCOUNT, Fact
from app.research.prospects import LABELS, OPEN, STATUS_WORDS, Standing
from app.research.scoring_config import EXCLUDED, NEEDS_RESEARCH

MEALS = {
    "dissatisfaction": "the staff is unhappy with lunch today", "canteen": "there is an in-house canteen", "external_provider": "an outside provider supplies lunch",
    "shared_meals": "shared or free meals are offered", "no_canteen": "there is no canteen", "subsidy": "meals are subsidised",
}
IN_HOUSE_CANTEEN = "There is an in-house canteen. It does not exclude the company, but earns no canteen points unless a source shows dissatisfaction with it"
# The categories of config/research.yaml that earn points. "other" does not.
BENEFITS = {
    "mobility": "mobility", "childcare": "childcare", "pension": "pension", "health_fitness": "health and fitness", "home_office": "home office", "flexible_hours": "flexible hours",
    "extra_leave": "extra leave", "training": "training", "drinks_snacks": "drinks and snacks", "discounts": "discounts", "events": "events",
}
WORK = {"production": "production", "laboratory": "laboratory", "warehouse": "warehouse", "shifts": "shifts", "office_first": "mostly in the office"}
_SIGNALS = {
    "new_site": "new site", "relocation": "relocation", "expansion": "expansion of a site", "return_to_office": "return to the office", "headcount_growth": "growing staff",
    "funding": "new funding", "workplace_change": "change of the workplace", "benefits_initiative": "new benefits", "relevant_vacancy": "open position",
}
_STATUS = {"planned": "Planned", "completed": "Completed", "in_progress": "Under way", "in_force": "In force", "reported": "Reported"}
# A ground-breaking is a finished step, but what it started is not built yet. "14 months after the ground-breaking" is about the finished building.
_STARTED = re.compile(r"(?i)\bspatenstich|\bbaubeginn|\bground[- ]?breaking")
_SINCE = re.compile(r"(?i)\b(?:nach|seit|after|since)\b(?:\s+\w+){0,2}?\s+(?:spatenstich|baubeginn|ground)")
ROLE = "A relevant role is named. Whether this person decides about purchases is not confirmed."

OPEN_ITEMS = {
    "industry": "Industry", "work_type": "Way of working", "on_site": "People on site", "canteen": "Canteen situation", "benefits": "Benefits", "people": "Relevant contact", "signals": "Buying signals",
}
WHERE = {
    "industry": "Imprint and home page, or set it by hand", "work_type": "Careers page and job advertisements", "on_site": "Pages about its sites, careers page and press releases",
    "canteen": "Benefits pages and job advertisements", "benefits": "Careers and benefits pages", "people": "Team, contact and careers pages",
    "signals": "Press releases, news and job advertisements",
}
NOTE_ORDER = {k: n for n, k in enumerate((
    "record", "estimate", "fully_remote", "in_house_canteen", "canteen_contested", "several_sites", "ageing", "undated", "role", "meals", "same_event", "signal_elsewhere", "signal_not_counted"))}
_NOT_IN_TEXT = frozenset({"same_event", "signal_elsewhere", "signal_not_counted", "role"})  # shown below the score, but too much for a reason


def meal(kind: str) -> str:
    return MEALS.get(kind, kind.replace("_", " "))


def criterion(key: str) -> str:
    return LABELS[key]


def _only_started(details: Mapping) -> bool:
    quotations = [str(e.get("quotation") or "") for e in details.get("evidence") or ()]
    return any(_STARTED.search(q) for q in quotations) and not any(_SINCE.search(q) for q in quotations)


def signal(fact: Fact) -> str:
    d = fact.details
    if fact.field == "hiring":
        what = f"{fact.value} open positions" if d.get("kind") == "openings" else f"Open position: {fact.value}"
        return what + (f" in {d['place']}" if d.get("place") else "")
    what = "takeover of a business" if d.get("topic") == "takeover" else "change of canteen or catering" if d.get("topic") == "meals" else _SIGNALS.get(str(fact.value), str(fact.value).replace("_", " "))
    status = _STATUS.get(str(d.get("status")))
    if status == "Completed" and _only_started(d):
        status = "Construction started"
    text = f"{status}: {what}" if status else what.capitalize()
    return text + (f" in {d['town']}" if d.get("town") else "") + (f" ({d['date']})" if d.get("date") else "")


def fact(fact: Fact) -> str:
    d = fact.details
    if fact.field == "industry":
        return f"Target industry: {str(fact.value).replace('_', ' ')}"
    if fact.field == "work_type":
        return f"Work on site: {WORK.get(str(fact.value), str(fact.value))}"
    if fact.field == SITE_HEADCOUNT:
        town = d["site"]["town"]
        if d["label"] == ESTIMATED:
            number = str(d["low"]) if d["low"] == d["high"] else f"{d['low']} to {d['high']}"
            return f"An estimated {number} people at the site in {town}"
        return f"{fact.value} people at the site in {town}"
    if fact.field == "meals":
        text = meal(str(fact.value))
        return text[0].upper() + text[1:]
    if fact.field == "benefit":
        return f"Benefit: {BENEFITS.get(str(fact.value), str(fact.value))}"
    if fact.field == "decision_maker":
        state = "Confirmed" if d.get("confirmed_by_person") or d.get("source_quality") == MANUAL else "Proposed"
        return f"{state} contact: {fact.value}{' (' + str(d['title']) + ')' if d.get('title') else ''}"
    if fact.field == "company_status":
        return f"The company is {STATUS_WORDS.get(str(fact.value), str(fact.value))}"
    return signal(fact)


def open_item(item: str, up_to: float, pages: int, *, known: bool) -> str:
    label = OPEN_ITEMS[item]
    if known:
        return f"{label}: more is possible, up to {up_to:g} points."
    read = f" Not found on {pages} page{'s' if pages != 1 else ''} read." if pages else " No page of the company could be read."
    return f"{label}: unknown, up to {up_to:g} points.{read}"


def _joined(texts: Sequence[str]) -> str:
    return "; ".join(t.rstrip(".") for t in texts)


def explain(
    standing: Standing, components: Mapping[str, Mapping[str, object]], missing: Sequence[Mapping[str, object]], notes: Sequence[Mapping[str, object]],
    total: float, level: str | None, *, reasons: int, unknown_from: float,
) -> dict[str, object]:
    """The explanation as one text, and in parts that link to their evidence."""
    strongest = sorted((c for k, c in components.items() if k != "evidence" and c["points"] > 0), key=lambda c: (-c["points"], str(c["label"])))[:reasons]
    for_it = [{"component": c["label"], "points": c["points"], "text": _joined([f["text"] for f in c["facts"]]), "evidence": [e for f in c["facts"] for e in f["evidence"]]} for c in strongest]
    unknown = [m for m in missing if m["up_to"] >= unknown_from]
    told = [n for n in notes if n["key"] not in _NOT_IN_TEXT]
    if standing.state == EXCLUDED:
        excluded = _joined([c.text for c in standing.criteria if c.state == "negative"])
        return {"text": f"Excluded: {excluded}.", "for": [], "unknown": [], "notes": [], "blocked_by": []}
    blocked = [{"label": criterion(c.key), "text": c.text} for c in standing.criteria if c.state == OPEN]
    parts = [f"{total:g} points" + (f" ({level})." if level else " so far, without a level.")]
    if blocked:
        parts.append(f"Still open: {_joined([b['text'] for b in blocked])}.")
    if for_it:
        parts.append(f"For it: {_joined([r['text'] for r in for_it])}.")
    for words, known in (("Unknown", False), ("More is possible", True)):
        if items := [m for m in unknown if m["known_in_part"] == known]:
            parts.append(f"{words}: " + "; ".join(f"{str(m['label']).lower()}, up to {m['up_to']:g} points" for m in items) + ".")
    if told:
        parts.append(f"Note: {_joined([str(n['text']) for n in told])}.")
    return {"text": " ".join(parts), "for": for_it, "unknown": [dict(m) for m in unknown], "notes": told, "blocked_by": blocked if standing.state == NEEDS_RESEARCH else []}
