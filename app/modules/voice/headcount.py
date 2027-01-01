"""Which of the numbers in a sentence is the number of people on site. For German and English, after words became figures.

An answer can hold several numbers ("500 worldwide, 30 here"), a range ("between 40 and 60") or a limit ("not even 50").
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Headcount:
    low: int
    high: int  # the same as `low` for a single number
    under: bool = False  # "not quite 50": the number itself is not reached


_CLAUSE = re.compile(r"[;!?]|,(?!\d)|\.(?=\s+(?!stock|etage|og\b)[a-zäöü])|\b(?:aber|sondern|but|whereas)\b|(?=\bdavon\b)")
_NUMBER = re.compile(
    r"(?:\b(?:zwischen|between)\s+(?P<a>\d{1,5})\s+(?:und|and)\s+(?P<b>\d{1,5})"
    r"|(?<![\d:.,])(?P<c>\d{1,5})\s*(?:-|–|\bbis\b|\bto\b|\boder\b|\bor\b)\s*(?P<d>\d{1,5})"
    r"|(?<![\d:.,])(?P<n>\d{1,5}))(?![\d%]|[:.,]\d|(?:st|nd|rd|th)\b)")
# What follows makes it a number of something else.
_OTHER_THING = re.compile(
    r"\s*(?:\.\s*(?:stock|etage|og\b)|(?:%|(?:prozent|percent|uhr|euros?|tage?n?|jahre?n?|wochen?|monate?n?|minuten?|standorte?n?|büros|etagen|stockwerke?"
    r"|days?|years?|weeks?|months?|minutes?|sites?|offices|locations|floors?|buildings?)\b|[ap]\.?\s?m\b|o'?\s?clock))")
_NEGATED = re.compile(r"\b(?:nicht|not|statt|instead of|rather than)\s+$")
_UNDER = re.compile(r"\b(?:unter|weniger als|knapp|fast|keine|nicht ganz|noch keine|under|below|fewer than|less than|almost|nearly|just under|not even|not quite)\s+$")
_PART_OF = re.compile(r"\b(?:von|of)\s+(?:den\s+|unseren\s+|insgesamt\s+|the\s+|our\s+)?$")
_ON_SITE = re.compile(
    r"\bhier\b|vor ort|am standort|diesem standort|im büro|\bdavon\b|\bhere\b|on.?site|at this (?:site|office)|in the office|of (?:which|those)\b")
_COMPANY_WIDE = re.compile(r"weltweit|deutschlandweit|europaweit|firmenweit|konzern|ganzen? (?:firma|unternehmen)|worldwide|global|nationwide|company.?wide|whole company|in the group|across (?:all|the)")
_TOTAL = re.compile(r"insgesamt|\bgesamt\b|in total|overall|altogether")
_PAST = re.compile(r"\b(?:früher|damals|vorher|letztes jahr|vor corona|used to|we were|last year|before covid)\b")
# "500 worldwide 30 here", as a recogniser writes it without the comma: the word belongs to the number before it.
_NEXT_COUNT = re.compile(r"(\d\s+(?:\w+\s+){0,2}?(?:weltweit|worldwide|globally|insgesamt|in total|konzern|group|here|hier))\b(?=[^.,;]*\d)")


def headcount(text: str) -> Headcount | None:
    """The number on site, or None. A number that counts the whole company only says that there are at most that many here."""
    found: list[tuple[int, int, Headcount]] = []  # rank, position, count
    position = 0
    for clause in _CLAUSE.split(_NEXT_COUNT.sub(r"\1,", text.lower())):
        for match in _NUMBER.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():]
            if _OTHER_THING.match(after) or _NEGATED.search(before):
                continue
            if match["n"] is not None:
                low = high = int(match["n"])
            else:
                low, high = int(match["a"] or match["c"]), int(match["b"] or match["d"])
                if high <= low:
                    low = high = high or low
            if high <= 0:
                continue
            if _ON_SITE.search(clause):
                rank = 0
            elif _COMPANY_WIDE.search(clause):
                rank = 4
            elif _PAST.search(clause) or _PART_OF.search(before):
                rank = 3
            elif _TOTAL.search(clause):
                rank = 2
            else:
                rank = 1
            position += 1
            count = Headcount(0, high) if rank == 4 else Headcount(low, high, bool(_UNDER.search(before)))
            found.append((rank, position, count))
    return min(found, key=lambda f: f[:2])[2] if found else None
