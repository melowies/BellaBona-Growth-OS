"""The words for one proposed fact, the same on the pages and in the export. A fact is a plain row as `results.as_row` gives it.

"Verified" is kept for what a person confirmed, so a headcount that a page states for the site is called "stated".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.research import phrases
from app.research.dates import last_day
from app.research.facts import (
    AGEING, CONTESTED, CURRENT, ESTIMATED, EXPIRED, HIGH, LOW, MEDIUM, ORDER, SITE_HEADCOUNT, UNCERTAIN, UNDATED, UNDATED_LIVE, UNKNOWN, UPCOMING, VERIFIED, Fact,
)
from app.research.prospects import STATUS_WORDS

Row = Mapping[str, object]
FIELDS = {
    SITE_HEADCOUNT: "People at the site", "employee_count": "Headcount", "work_type": "Way of working", "decision_maker": "Contact", "meals": "Lunch", "benefit": "Benefit",
    "buying_signal": "Buying signal", "hiring": "Vacancy", "legal_name": "Legal name", "website": "Website", "industry": "Industry", "location": "Address", "site_list": "Sites",
    "company_status": "Company status",
}
HEADCOUNT_LABELS = {VERIFIED: "Stated for this site", ESTIMATED: "Estimate", UNCERTAIN: "Uncertain", UNKNOWN: "Unknown"}
CONFIRMED_BY_PERSON = "Confirmed by a person"
FRESHNESS = {CURRENT: "Current", UPCOMING: "Planned", AGEING: "Ageing", UNDATED_LIVE: "Undated, still on the page", UNDATED: "Undated", EXPIRED: "Outdated"}
CONFIDENCE = {HIGH: "High", MEDIUM: "Medium", LOW: "Low", CONTESTED: "Contested"}
# Kinds of findings that were partly wrong when tested on unseen companies: exports/phase4c/accuracy.md.
CHECKED_BY_PERSON = frozenset({SITE_HEADCOUNT, "employee_count", "decision_maker", "buying_signal", "hiring"})
CHECK = "Check needed"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_CODE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")
_WORK = phrases.WORK | {"fully_remote": "everybody works remotely"}


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def words(text: object) -> str:
    """Text written by the rules, without internal names: "no_canteen" is "no canteen"."""
    return _CODE.sub(lambda m: m.group().replace("_", " "), str(text or ""))


def day(value: object) -> str:
    """"2026", "Mar 2026" or "3 Mar 2026"."""
    try:
        parts = [int(p) for p in str(value)[:10].split("-")]
        last_day("-".join(f"{p:02d}" for p in parts))
        return " ".join([*(str(p) for p in parts[2:]), *(_MONTHS[p - 1] for p in parts[1:2]), str(parts[0])])
    except (ValueError, IndexError):
        return str(value or "")


def evidence(fact: Row, *roles: str) -> list[Row]:
    return [i for i in fact["details"].get("evidence") or () if not roles or i["role"] in roles]


def supporting(fact: Row) -> list[Row]:
    return evidence(fact, "supports", "conflicts")


def is_unknown(fact: Row) -> bool:
    return fact["field"] == SITE_HEADCOUNT and fact["details"]["label"] == UNKNOWN


def from_person(fact: Row) -> bool:
    return bool(fact["details"].get("confirmed_by_person")) or fact["details"].get("source_quality") == "manual"


def needs_check(fact: Row) -> bool:
    return fact["field"] in CHECKED_BY_PERSON and not is_unknown(fact) and not from_person(fact)


def freshness(fact: Row) -> str | None:
    """How far the fact holds today. An estimate needs all its statements, so the weakest one decides."""
    if fact["state"] in FRESHNESS:
        return str(fact["state"])
    states = [str(i["state"]) for i in supporting(fact)]
    return max(states, key=ORDER.index) if states else None


def date_words(fact: Row) -> str:
    """The date of the statement, never the day of our visit without saying so."""
    items = [i for i in supporting(fact) if i.get("date")]
    if not items:
        return "Undated"
    newest = max(items, key=lambda i: (last_day(str(i["date"])), str(i["date"])))
    return item_date(newest)


def item_date(item: Row) -> str:
    if not item.get("date"):
        return "Undated"
    before = {"observed": "Seen ", "published": "Page of ", "entered": "Entered "}.get(str(item.get("date_basis")), "")
    return before + day(item["date"])


def site_address(fact: Row) -> str:
    site = fact["details"].get("site") or {}
    return ", ".join(x for x in (site.get("street"), " ".join(p for p in (site.get("postcode"), site.get("town")) if p)) if x)


def people(fact: Row) -> str:
    """The number of a headcount as far as it is known, for example "estimated 84 to 120". It never stands without the word
    that says it was worked out, because a number is copied without its label."""
    d = fact["details"]
    if fact["field"] == SITE_HEADCOUNT and d["label"] == UNKNOWN:
        return "unknown"
    if fact["state"] == CONTESTED:
        return " or ".join(dict.fromkeys(str(v) for v in (d.get("values") or str(fact["value"]).split(", "))))
    low, high = d.get("low"), d.get("high")
    if high is None:
        return str(fact["value"])
    if low is None:
        return f"at most {high}"
    if d.get("label") in (ESTIMATED, UNCERTAIN):
        return ("estimated " if d["label"] == ESTIMATED else "possibly ") + (str(low) if low == high else f"{low} to {high}")
    if low == high:
        return str(low)
    stated = {"about": "about ", "more_than": "more than ", "almost": "almost "}.get(str(d.get("wording") or ""), "")
    return f"{stated}{fact['value']}" if stated or d.get("label") == VERIFIED else f"{low} to {high}"


def scope(fact: Row) -> str:
    d = fact["details"]
    town = d.get("town") or d.get("place")
    return {
        "global": "Worldwide, not this site", "germany": "Germany, not this site", "regional": f"Region{f' {town}' if town else ''}, not this site",
        "location": f"Site in {town}" if town else "One site"}.get(str(d.get("scope")), "Whole company, not this site")


def value(fact: Row, industries: Mapping[str, str]) -> str:
    field, raw, d = fact["field"], str(fact["value"] or ""), fact["details"]
    if field in (SITE_HEADCOUNT, "employee_count"):
        text = people(fact)
        return "Unknown" if text == "unknown" else f"{capital(text)} people"
    if field == "industry":
        return industries.get(raw) or capital(words(raw))
    if field == "work_type":
        return capital(_WORK.get(raw) or words(raw))
    if field == "meals":
        return capital(phrases.meal(raw))
    if field == "benefit":
        return capital(phrases.BENEFITS.get(raw) or words(raw))
    if field == "company_status":
        return capital(STATUS_WORDS.get(raw) or words(raw))
    if field == "site_list":
        towns = list(d.get("towns") or d.get("named_towns") or ())
        return ("One site" if d.get("kind") == "single_site" else "Several sites") + (f": {', '.join(map(str, towns))}" if towns else "")
    if field == "hiring" and d.get("kind") == "no_vacancies":
        return "No vacancies at the moment"
    if field in ("hiring", "buying_signal"):
        undated = {k: v for k, v in d.items() if k != "date"}  # the date has its own place
        return phrases.signal(Fact(field, raw, str(fact["state"]), None, (), undated))
    return raw


def confidence_reason(fact: Row) -> str:
    """Why the confidence is what it is, by the same rules that set it."""
    d, items = fact["details"], supporting(fact)
    if from_person(fact):
        return "A person entered or confirmed it in the company record."
    if fact["state"] == CONTESTED:
        return "Sources disagree, so it is not used for eligibility or score."
    if d.get("label") in (ESTIMATED, UNCERTAIN):
        return words(d.get("method_text"))
    direct = any(i["quality"] in ("official", "register") for i in items)
    if fact["confidence"] == HIGH:
        return "The company or a register says so in a dated, current statement."
    if fact["confidence"] == MEDIUM:
        return "The company or a register says so, but the statement is undated or ageing." if direct else "At least two independent sources say so."
    if fact["state"] == EXPIRED:
        return "The statement is outdated."
    if d.get("machine_readable"):
        return "Only the markup of the page says so."
    return "The page is undated and may be old." if direct else "Only one source outside the company says so."


def disagreement(fact: Row) -> str:
    """What contradicts it, in one sentence, or nothing."""
    d = fact["details"]
    if d.get("contradiction"):
        return capital(words(d["contradiction"])).rstrip(".") + "."
    values: Sequence[object] = d.get("values") or d.get("statuses") or ()
    return f"Stated: {', '.join(words(v) for v in values)}." if len(values) > 1 else ""
