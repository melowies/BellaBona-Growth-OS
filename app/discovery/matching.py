"""Word-boundary keyword matching for German company names.

Plain substring matching misclassifies ("ki" inside "Kirche", "media" inside "Intermediate").
Keywords are therefore matched against whole words of the umlaut-folded name:

  word       the whole word
  word*      a word that starts with it (German compounds: "sparkasse*" -> "Sparkassenverband")
  *word      a word that ends with it ("*bank" -> "Consorsbank")
  "a b"      a phrase of whole words ("life science")

The same syntax is used in config/discovery.yaml, so rules stay data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from app.discovery.normalize import fold_german

_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def words_of(text: str | None) -> list[str]:
    # "&" is a word of its own: "Weber & Partner" is a partnership, "Ihr Partner für Heizung" is not.
    folded = fold_german(text).replace("&", " und ")
    return [w for w in _NON_ALNUM.sub(" ", folded).split() if w]


@dataclass(frozen=True)
class Keyword:
    raw: str
    core: str  # folded, words separated by single spaces
    starts: bool
    ends: bool

    @property
    def is_phrase(self) -> bool:
        return " " in self.core


@lru_cache(maxsize=4096)
def compile_keyword(raw: str) -> Keyword:
    text = fold_german(raw).replace("&", " und ").strip()
    ends = text.startswith("*")
    starts = text.endswith("*")
    core = " ".join(_NON_ALNUM.sub(" ", text.strip("*")).split())
    return Keyword(raw=raw, core=core, starts=starts, ends=ends)


class NameIndex:
    """Pre-tokenised text, so many keywords can be tested cheaply."""

    def __init__(self, text: str | None) -> None:
        self.words = words_of(text)
        self.wordset = set(self.words)
        self.spaced = " " + " ".join(self.words) + " "

    def matches(self, keyword: str) -> bool:
        kw = compile_keyword(keyword)
        if not kw.core:
            return False
        if kw.is_phrase:
            if kw.starts:
                return (" " + kw.core) in self.spaced
            if kw.ends:
                return (kw.core + " ") in self.spaced
            return (" " + kw.core + " ") in self.spaced
        if kw.starts and kw.ends:
            return any(kw.core in w for w in self.words)
        if kw.starts:
            return any(w.startswith(kw.core) for w in self.words)
        if kw.ends:
            return any(w.endswith(kw.core) and len(w) > len(kw.core) for w in self.words)
        return kw.core in self.wordset

    def first_match(self, keywords: list[str]) -> str | None:
        for kw in keywords:
            if self.matches(kw):
                return kw
        return None

    def all_matches(self, keywords: list[str]) -> list[str]:
        return [kw for kw in keywords if self.matches(kw)]
