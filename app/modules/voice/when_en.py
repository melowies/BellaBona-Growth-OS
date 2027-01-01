"""Reads a day, a time and a number of people from spoken English. The same functions as when.py has for German."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from app.modules.voice.headcount import Headcount, headcount

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
_ONES = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_VALUES = {w: n for n, w in enumerate(_ONES)} | {w: (n + 2) * 10 for n, w in enumerate(_TENS)}
_SCALES = {"dozen": 12, "hundred": 100, "thousand": 1000}
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12,
             **{f"{w}th": n for n, w in enumerate(_ONES) if n > 12}, "twentieth": 20, "thirtieth": 30}
_ANY = "|".join(sorted((*_VALUES, *_SCALES, *_ORDINALS), key=len, reverse=True))
_RUN = re.compile(rf"\b(?:an?\s+(?=(?:dozen|hundred|thousand)\b))?(?:{_ANY})(?:(?:\s+and\s+|[\s-]+)(?:{_ANY}))*\b", re.I)
_MONTH = "|".join(MONTHS)
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\b(?:,?\s*(\d{{4}}))?", re.I)
_MONTH_DAY = re.compile(rf"\b({_MONTH})\s+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\b(?!:)(?:,?\s*(\d{{4}}))?", re.I)
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)
_HALF = re.compile(r"\bhalf\s+(?:past\s+)?(\d{1,2})\b", re.I)
_QUARTER = re.compile(r"\b(?:a\s+)?quarter\s+(past|after|to)\s+(\d{1,2})\b", re.I)
_MARKED = re.compile(r"\b(\d{1,2})(?:[:. ](\d{2}))?\s*(?:[ap]\.?\s?m\b|o'?\s?clock)", re.I)
_CLOCK = re.compile(r"\b(\d{1,2})(?::([0-5]\d)| ([0-5]\d))\b(?!\s*(?:people|employees))")
_NOT_TIME = rf"(?!(?:st|nd|rd|th)\b|\s*(?:%|(?:percent|people|employees|of|{_MONTH}|weeks?|days?)\b|[:.]?\d))"
_AT = re.compile(rf"\b(?:at|around|about|by|{'|'.join(DAYS)}),?\s+(\d{{1,2}})\b{_NOT_TIME}", re.I)
CHOICE = re.compile(
    rf"\bthe (?:(first|1st|earlier|former)|(second|2nd|last|later|latter|other))\b(?!\s+(?:of|{_MONTH})\b)"
    r"|\b(?:(first|1st|earlier)|(second|2nd|last|later)) (?:one|option|slot|date|time|appointment|works)\b", re.I)


def _run(match: re.Match[str]) -> str:
    """"a hundred and twenty" is 120, but "ten thirty" stays "10 30"."""
    done: list[str] = []
    total = part = last = 0
    open_number = False
    for word in re.findall(r"[a-z]+", match[0].lower()):
        if word in ("a", "an"):
            total, part, last, open_number = 0, 1, 1, True
        elif word == "and":
            continue
        elif word in _SCALES:
            total, part, last, open_number = total + (part or 1) * _SCALES[word], 0, _SCALES[word], True
        else:
            value = _VALUES.get(word) if word in _VALUES else _ORDINALS[word]
            fits = open_number and (last >= 100 and value < last or last in range(20, 100, 10) and 0 < value < 10)
            if open_number and not fits:
                done.append(str(total + part))
                total = part = 0
            part, last, open_number = part + value, value, True
            if word in _ORDINALS:
                number = total + part
                done.append(f"{number}{'th' if number % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')}")
                total, part, open_number = 0, 0, False
    return " ".join([*done, str(total + part)] if open_number else done)


def digits(text: str) -> str:
    # "one" is mostly no number ("the first one"), so alone it only counts as a time.
    def number(match: re.Match[str]) -> str:
        if match[0].lower() == "one" and not (re.match(r"\s*(?:o'?\s?clock|[ap]\.?\s?m\b)", text[match.end():], re.I) or re.search(r"\b(?:at|past|to)\s+$", text[:match.start()], re.I)):
            return match[0]
        return re.sub(r"^(\d+(?:st|nd)) 1$", r"\1 one", _run(match))

    return _RUN.sub(number, re.sub(r"\ba couple (?:of )?(?=hundred\b)", "two ", text, flags=re.I))


def read_time(text: str) -> time | None:
    text = digits(text)
    low = text.lower()
    if re.search(r"\b(?:noon|midday)\b", low):
        return time(12)
    if m := _HALF.search(text):
        hour, minute = int(m[1]), 30
    elif m := _QUARTER.search(text):
        hour, minute = (int(m[2]) - 1, 45) if m[1].lower() == "to" else (int(m[2]), 15)
    elif m := _MARKED.search(text) or _CLOCK.search(text):
        hour, minute = int(m[1]), int(m[2] or (m[3] if m.re is _CLOCK else 0) or 0)
    elif m := _AT.search(text):
        hour, minute = int(m[1]), 0
    else:
        return None
    morning = re.search(r"\d\s*a\.?\s?m\b|\bmorning\b", low)
    later = re.search(r"\d\s*p\.?\s?m\b|\b(?:afternoon|evening)\b", low)
    if hour < 12 and (later or hour <= 6 and not morning):  # "at two" is an afternoon in an office
        hour += 12
    return time(hour, minute) if hour < 24 and minute < 60 else None


def _next(month: int, day: int, year: str | None, today: date) -> date | None:
    try:
        found = date(int(year or today.year), month, day)
        return found if year or found >= today else found.replace(year=today.year + 1)
    except ValueError:
        return None


def read_day(text: str, today: date) -> date | None:
    low = digits(text).lower()
    months = [m.lower() for m in MONTHS]
    if m := _DAY_MONTH.search(low):
        return _next(months.index(m[2]) + 1, int(m[1]), m[3], today)
    if m := _MONTH_DAY.search(low):
        return _next(months.index(m[1]) + 1, int(m[2]), m[3], today)
    weekday = next((n for n, name in enumerate(DAYS) if re.search(rf"\b{name.lower()}", low)), None)
    for m in _ORDINAL.finditer(low):  # "Tuesday the 12th"; "the first one" is no date unless the weekday says so
        found = next((d for d in (today + timedelta(days=n) for n in range(1, 62)) if d.day == int(m[1])), None)
        if found and (int(m[1]) > 3 or found.weekday() == weekday):
            return found
    if "day after tomorrow" in low:
        return today + timedelta(days=2)
    if "tomorrow" in low:
        return today + timedelta(days=1)
    if weekday is None:
        return None
    ahead = (weekday - today.weekday() - 1) % 7 + 1
    if "next week" in low:
        ahead = 7 - today.weekday() + weekday
    elif m := re.search(r"\bin (\d|a) weeks?\b", low):
        ahead = 7 * (1 if m[1] == "a" else int(m[1])) - today.weekday() + weekday
    return today + timedelta(days=ahead)


_HOUR_SAID = re.compile(r"\bat \d{1,2}(?::\d\d)?\b(?!\s*(?:people|employees|staff|colleagues|persons))")


def names_weekday_only(text: str) -> bool:
    """"Tuesday" without a date or a week."""
    low = digits(text).lower()
    return any(re.search(rf"\b{d.lower()}", low) for d in DAYS) and "week" not in low and not any(p.search(low) for p in (_DAY_MONTH, _MONTH_DAY, _ORDINAL))


def _vague(text: str) -> str:
    """"one twenty" is 120, "the high forties" is about 48, "a few dozen" is too vague to decide on."""
    text = re.sub(rf"\bone[ -](?=(?:{'|'.join(_TENS)})\b)", "a hundred and ", text, flags=re.I)
    text = re.sub(r"\b(?:a )?(?:few|several|couple of) dozen\b", "24 to 60", text, flags=re.I)
    text = re.sub(r"\b(?:a )?(?:few|several) hundred\b", "200", text, flags=re.I)
    return re.sub(
        rf"\b(?:(low|mid|high)[ -])?({'|'.join(w[:-1] + 'ies' for w in _TENS)})\b",
        lambda m: str(_VALUES[m[2].lower()[:-3] + "y"] + {"low": 2, "high": 8}.get((m[1] or "").lower(), 5)), text, flags=re.I)


def read_headcount(text: str) -> Headcount | None:
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", digits(_vague(text)))
    # A date or a time of day is no headcount: "the 5th of January at 11".
    return headcount(_HOUR_SAID.sub(" ", _MONTH_DAY.sub(" ", _DAY_MONTH.sub(" ", text.lower()))))


def read_people(text: str) -> int | None:
    found = read_headcount(text)
    return (found.low or found.high) if found else None


def say_day(day: date) -> str:
    end = "th" if day.day in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(day.day % 10, "th")
    return f"{DAYS[day.weekday()]} the {day.day}{end} of {MONTHS[day.month - 1]}"


def say_time(at: time) -> str:
    """Without "a.m.", which a voice reads as a word."""
    if at.hour == 12 and not at.minute:
        return "12 noon"
    return f"{(at.hour - 1) % 12 + 1}" + (f":{at.minute:02d}" if at.minute else "") + (" in the morning" if at.hour < 12 else " in the afternoon")


def say_hour(hour: int) -> str:
    return say_time(time(hour))


def say_slot(at: datetime) -> str:
    return f"{say_day(at.date())} at {say_time(at.time())}"


def say_appointment(name: str, at: datetime) -> str:
    return f"{name} on {say_slot(at)}"
