"""Reads a day, a time and a number of people from spoken German."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from app.modules.voice.config import Booking
from app.modules.voice.headcount import Headcount, headcount

DAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
_ONES = ("null", "ein", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn")
_TENS = {"zwanzig": 20, "dreißig": 30, "vierzig": 40, "fünfzig": 50, "sechzig": 60, "siebzig": 70, "achtzig": 80, "neunzig": 90}


def _numbers() -> dict[str, int]:
    small = {w: n for n, w in enumerate(_ONES)} | {"eins": 1, "zwo": 2}
    for word, ten in _TENS.items():
        small[word] = ten
        small |= {f"{_ONES[n]}und{word}": ten + n for n in range(1, 10)}
    out = dict(small)
    for n in range(1, 10):
        for prefix in ((_ONES[n], "") if n == 1 else (_ONES[n],)):
            out[f"{prefix}hundert"] = n * 100
            out |= {f"{prefix}hundert{w}": n * 100 + v for w, v in small.items() if v}
    return out | {"tausend": 1000, "eintausend": 1000}


NUMBERS = _numbers()
_WORDS = re.compile(r"\b(" + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r")\b", re.I)
# "ein" is mostly an article, so it only counts before "Uhr".
_ORDINAL = re.compile(r"\b(" + "|".join(sorted(NUMBERS, key=len, reverse=True)) + r"|ers|drit|sieb)(?:s?ten?)\b", re.I)
_CLOCK = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*uhr(?:\s*(\d{1,2})\b)?|\b(\d{1,2}):(\d{2})\b", re.I)
_HALF = re.compile(r"\bhalb\s+(\d{1,2})\b", re.I)
_AT = re.compile(r"\b(?:um|gegen|ab)\s+(\d{1,2})\b(?!\s*(?:uhr|[.:]\d))", re.I)
# A date in figures needs the dot between day and month, or "um 11." at the end of a sentence would be the 1st of January.
_DATE = re.compile(r"\b(\d{1,2})(?:\.\s*(\d{1,2})\.|\.?\s*(" + "|".join(MONTHS) + r"))(?:\s*(\d{4}))?", re.I)


CHOICE = re.compile(r"\b(?:de[rnm]|das|die|beim)\s+(?:(erste|frühere)|(zweite|letzte|spätere))[rsnm]?\b(?!\s*(?:januar|februar|märz|april|mai|ju[nl]i|august|\w+ber))", re.I)


def digits(text: str) -> str:
    text = _ORDINAL.sub(lambda m: f"{ {'ers': 1, 'drit': 3, 'sieb': 7}.get(m[1].lower()) or NUMBERS.get(m[1].lower())}.", text)
    return _WORDS.sub(lambda m: m[1] if m[1].lower() == "ein" and not re.match(r"\s+uhr", text[m.end():], re.I) else str(NUMBERS[m[1].lower()]), text)


def read_time(text: str) -> time | None:
    text = digits(text)
    if m := _HALF.search(text):
        hour, minute = int(m[1]) - 1, 30
    elif m := _CLOCK.search(text):
        hour, minute = int(m[1] or m[4]), int(m[2] or m[3] or m[5] or 0)
    elif m := _AT.search(text):
        hour, minute = int(m[1]), 0
    else:
        return None
    if hour < 7 and (hour <= 5 or "nachmittag" in text.lower()):  # "um zwei" is an afternoon in an office
        hour += 12
    return time(hour, minute) if hour < 24 and minute < 60 else None


def read_day(text: str, today: date) -> date | None:
    low = digits(text).lower()
    if m := _DATE.search(low):
        month = int(m[2]) if m[2] else [x.lower() for x in MONTHS].index(m[3]) + 1
        try:
            found = date(int(m[4] or today.year), month, int(m[1]))
        except ValueError:
            return None
        return found if m[4] or found >= today else found.replace(year=today.year + 1)
    if "übermorgen" in low:
        return today + timedelta(days=2)
    if re.search(r"(?<!guten )\bmorgen\b(?! früh um)|morgen früh", low):
        return today + timedelta(days=1)
    for n, name in enumerate(DAYS):
        if re.search(rf"\b{name.lower()}", low):
            ahead = (n - today.weekday() - 1) % 7 + 1
            if re.search(r"(?:nächste|kommende|folgende)\w* woche", low):
                ahead = 7 - today.weekday() + n
            elif m := re.search(r"\bin (\d)\.? wochen?", low.replace("in einer woche", "in 1 woche")):
                ahead = 7 * int(m[1]) - today.weekday() + n
            return today + timedelta(days=ahead)
    return None


_HOUR_SAID = re.compile(r"\b(?:um|gegen)\s+\d{1,2}(?::\d\d)?\b(?!\s*(?:personen|leute|mitarbeit|menschen|kolleg))", re.I)


def names_weekday_only(text: str) -> bool:
    """"Dienstag" without a date or a week."""
    low = digits(text).lower()
    return any(re.search(rf"\b{d.lower()}", low) for d in DAYS) and not _DATE.search(low) and "woche" not in low


_GROUP = ("zweit", "dritt", "viert", "fünft", "sechst", "siebt", "acht", "neunt", "zehnt", "elft", "zwölft")


def _scaled(text: str) -> str:
    """Counts that are not a single number word: "zwölfhundert", "drei Dutzend", "ein paar hundert"."""
    text = re.sub(rf"\bzu ({'|'.join(_GROUP)})\b", lambda m: str(_GROUP.index(m[1].lower()) + 2), text, flags=re.I)  # "wir sind nur zu zwölft"
    text = re.sub(r"\b(?:ein )?(?:paar|mehrere|einige) dutzend\b", "24 bis 60", text, flags=re.I)  # too vague to decide on
    text = re.sub(r"\b(?:ein )?(?:paar|mehrere|einige) hundert\b", "200", text, flags=re.I)  # as "a couple of hundred" in English
    text = re.sub(r"\b(ein(?:em|en)?|\w+) dutzend\b", lambda m: str(12 * (1 if m[1].lower().startswith("ein") else NUMBERS[m[1].lower()])) if m[1].lower().startswith("ein") or m[1].lower() in NUMBERS else m[0], text, flags=re.I)
    text = re.sub(r"\b(\d{1,2}) dutzend\b", lambda m: str(int(m[1]) * 12), text, flags=re.I)
    text = re.sub(r"\banderthalb ?hundert\b", "150", text, flags=re.I)
    for factor, size in (("tausend", 1000), ("hundert", 100)):
        text = re.sub(rf"\b({'|'.join(_ONES[2:])}){factor}\b", lambda m, size=size: str(_ONES.index(m[1].lower()) * size), text, flags=re.I)
    return re.sub(r"\b(\w*hundert) (?=(?:\w+und)?\w+(?:zig|ßig)\b)", r"\1", text, flags=re.I)  # "hundert zwanzig"


def read_headcount(text: str) -> Headcount | None:
    # "Der erste Termin", "im zweiten Stock": an ordinal counts no people.
    text = re.sub(r"(?<=\d)[. ](?=\d{3}\b)", "", digits(_ORDINAL.sub(" ", _scaled(_DATE.sub(" ", text)))))
    # A date or a time of day is no headcount: "am 5. Januar um 11".
    return headcount(_HOUR_SAID.sub(" ", _DATE.sub(" ", text)))


def read_people(text: str) -> int | None:
    found = read_headcount(text)
    return (found.low or found.high) if found else None


def is_open(day: date, at: time | None, booking: Booking, today: date) -> bool:
    if day <= today or (day - today).days > booking.max_days_ahead or day.weekday() > 4 or f"{day:%m-%d}" in booking.closed_days:
        return False
    return at is None or time(booking.first_hour) <= at <= time(booking.last_hour)


def proposals(booking: Booking, today: date) -> list[datetime]:
    """The next free days for the two times the agent offers by itself."""
    out = []
    for weekday, hour in booking.proposals:
        day = today + timedelta(days=booking.days_ahead)
        while day.weekday() != weekday or not is_open(day, None, booking, today):
            day += timedelta(days=1)
        out.append(datetime.combine(day, time(hour)))
    return sorted(out)


def say_day(day: date) -> str:
    return f"{DAYS[day.weekday()]}, den {day.day}. {MONTHS[day.month - 1]}"


def say_time(at: time) -> str:
    return f"{at.hour} Uhr" + (f" {at.minute}" if at.minute else "")


def say_hour(hour: int) -> str:
    return str(hour)


def say_slot(at: datetime) -> str:
    return f"{say_day(at.date())}, um {say_time(at.time())}"


def say_appointment(name: str, at: datetime) -> str:
    return f"{name} am {say_slot(at)}"
