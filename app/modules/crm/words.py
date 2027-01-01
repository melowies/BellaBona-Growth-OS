"""CRM notes are stored in English. The sentences that rules wrote are shown in the language of the interface.

Only whole known sentences are translated: what a person or the model wrote stays as it is.
"""

from __future__ import annotations

import re
from datetime import datetime

from app import i18n

_BOOKED = re.compile(r"Booked: (tasting|online demo) on \w+, (\d{1,2} \w+ \d{4}), (\d\d:\d\d)\.")
_SENTENCE = re.compile(r"(?<=[.!?:])( +|\n+)")


def _sentence(text: str) -> str:
    return i18n._(text)


def note_words(note: str | None) -> str:
    if not note or i18n.language() == i18n.DEFAULT:
        return note or ""

    def booked(found: re.Match[str]) -> str:
        at = datetime.strptime(f"{found[2]} {found[3]}", "%d %B %Y %H:%M")
        kind = "Verkostung" if found[1] == "tasting" else "Online-Demo"
        return f"Gebucht: {kind} am {i18n.moment(at)}."

    parts = _SENTENCE.split(_BOOKED.sub(booked, note))
    return "".join(part if index % 2 else _sentence(part) for index, part in enumerate(parts))
