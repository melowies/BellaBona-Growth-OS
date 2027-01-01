"""Dates in running text, and how old a statement is. The date to compare with is always passed in, never the clock."""

from __future__ import annotations

from functools import lru_cache
import calendar
import re
from dataclasses import dataclass
from datetime import date

_MONTHS = {
    name: number for number, names in enumerate((
        ("januar", "january", "jan", "jänner"), ("februar", "february", "feb"), ("märz", "march", "mar", "mrz"), ("april", "apr"), ("mai", "may"),
        ("juni", "june", "jun"), ("juli", "july", "jul"), ("august", "aug"), ("september", "sept", "sep"), ("oktober", "october", "okt", "oct"),
        ("november", "nov"), ("dezember", "december", "dez", "dec")), start=1) for name in names}
_MONTH = rf"(?:{'|'.join(sorted(_MONTHS, key=len, reverse=True))})\b\.?"
_YEAR = r"(?:19|20)\d\d(?!\d)"
# Part of a year and the months it ends with.
_PARTS = {
    "anfang": 3, "beginn": 3, "early": 3, "frühjahr": 5, "frühling": 5, "spring": 5, "mitte": 7, "mid": 7, "sommer": 8, "summer": 8,
    "herbst": 11, "autumn": 11, "fall": 11, "ende": 12, "late": 12, "end of": 12, "winter": 12,
}
_DATE = re.compile(
    rf"(?P<iso>\b{_YEAR}-\d\d-\d\d\b)"
    rf"|(?<![\d.])(?P<d1>\d{{1,2}})\.\s?(?P<m1>\d{{1,2}})\.\s?(?P<y1>{_YEAR})"
    rf"|(?<!\d)(?P<d2>\d{{1,2}})(?:\.|st|nd|rd|th)?\s(?:of )?(?P<m2>{_MONTH}),?\s(?P<y2>{_YEAR})"
    rf"|\b(?P<m3>{_MONTH})\s(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?,\s(?P<y3>{_YEAR})"
    rf"|\b(?P<m4>{_MONTH})\s(?P<y4>{_YEAR})"
    rf"|\b(?P<h>(?:ersten?|zweiten?|1\.|2\.|first|second)\s?(?:halbjahr|jahreshälfte|half of))\s?(?P<y5>{_YEAR})"
    rf"|\b(?:(?P<q>[1-4])\.\s?quartal|q(?P<q2>[1-4]))[ /]?(?P<y6>{_YEAR})"
    rf"|\b(?P<part>{'|'.join(_PARTS)})\s(?:des jahres\s)?(?P<y7>{_YEAR})"
    rf"|(?<![\d.,/\-])(?P<y8>{_YEAR})(?![\d]|[.,]\d|-\d)", re.IGNORECASE)
# "Seit 1990", "founded in 1998": when something began is not when an event took place.
_START = re.compile(r"\b(?:seit|since|gegründet|gründung\w*|founded|established|est\.|anno|baujahr|©|copyright)\W+(?:\w+\W+){0,2}$", re.IGNORECASE)


@dataclass(frozen=True)
class TextDate:
    value: str  # YYYY, YYYY-MM or YYYY-MM-DD
    start: int
    end: int

    @property
    def last_day(self) -> date:
        return last_day(self.value)


def last_day(value: str) -> date:
    """The latest day an incomplete date can stand for."""
    parts = [int(p) for p in value.split("-")]
    year, month = parts[0], parts[1] if len(parts) > 1 else 12
    return date(year, month, parts[2] if len(parts) > 2 else calendar.monthrange(year, month)[1])


def first_day(value: str) -> date:
    parts = [int(p) for p in value.split("-")]
    return date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)


def _value(m: re.Match[str]) -> str | None:
    if m["iso"]:
        text = m["iso"]
    elif m["y1"]:
        text = f"{m['y1']}-{int(m['m1']):02d}-{int(m['d1']):02d}"
    elif m["y2"] or m["y3"]:
        n = "2" if m["y2"] else "3"
        text = f"{m['y' + n]}-{_MONTHS[m['m' + n].lower().rstrip('.')]:02d}-{int(m['d' + n]):02d}"
    elif m["y4"]:
        text = f"{m['y4']}-{_MONTHS[m['m4'].lower().rstrip('.')]:02d}"
    elif m["y5"]:
        text = f"{m['y5']}-{'06' if re.match(r'(?:1|e|f)', m['h'].lower()) else '12'}"
    elif m["y6"]:
        text = f"{m['y6']}-{int(m['q'] or m['q2']) * 3:02d}"
    elif m["y7"]:
        text = f"{m['y7']}-{_PARTS[m['part'].lower()]:02d}"
    else:
        text = m["y8"]
    try:
        last_day(text)
    except (ValueError, calendar.IllegalMonthError):
        return None  # "31.02.2026"
    return text


def dates_in(text: str, *, with_starts: bool = False) -> list[TextDate]:
    return list(_dates_in(text, with_starts))


# A page view reads the same quotations many times over; the answer depends on the text alone.
@lru_cache(maxsize=4096)
def _dates_in(text: str, with_starts: bool) -> tuple[TextDate, ...]:
    found = []
    for m in _DATE.finditer(text):
        value = _value(m)
        if value and (with_starts or not _START.search(text[max(0, m.start() - 40): m.start()])):
            found.append(TextDate(value, m.start(), m.end()))
    return tuple(found)


def months_between(earlier: date, later: date) -> float:
    return (later - earlier).days / 30.44


@dataclass(frozen=True)
class Validity:
    """Until when a fact counts as current and as ageing, in months. Beyond that it has expired."""

    current: float
    ageing: float


def freshness(moment: str | None, today: date, validity: Validity, *, planned: bool = False) -> str:
    """upcoming, current, ageing, expired or undated. A planned event ages from six months after its date on, because
    nobody confirmed it. Without a date nothing is ever current."""
    if not moment:
        return "undated"
    if planned:
        if last_day(moment) >= today:
            return "upcoming"
        age = months_between(last_day(moment), today)
        return "current" if age <= 6 else "ageing" if age <= validity.ageing else "expired"
    age = months_between(min(last_day(moment), today), today)
    return "current" if age <= validity.current else "ageing" if age <= validity.ageing else "expired"
