"""Page text with stable positions, so a quotation can be found and read in its surroundings.

Only whitespace, invisible characters (soft hyphen, zero-width) and typographic quotes are normalised. Every
replacement keeps the meaning; anything else a model changes in a quotation makes the quotation invalid.
"""

from __future__ import annotations

import re
import unicodedata
from functools import cached_property

_INVISIBLE = dict.fromkeys(map(ord, "\xad\u200b\u200c\u200d\u2060\ufeff"))
_QUOTES = str.maketrans({c: '"' for c in "„“”‟«»″"} | {c: "'" for c in "‚‘’‛‹›′`´"})
_SPACE = re.compile(r"\s+")
_ABBREVIATION = re.compile(
    r"(?:\b(?:ca|bzw|inkl|zzgl|Dr|Prof|Dipl|Ing|Kfm|Nr|Str|St|b|z|B|d|h|u|a|i|e|V|Co|Inc|Ltd|ggf|evtl|sog|Mio|Mrd|Tsd|approx|No|Mr|Mrs|Ms)|(?<!\d)\d{1,2})\.$"
)


def clean(text: str) -> str:
    """One space per gap, one line break per block break, straight quotes, no invisible characters."""
    text = unicodedata.normalize("NFC", text).translate(_INVISIBLE).translate(_QUOTES)
    return _SPACE.sub(lambda m: "\n" if "\n" in m.group() else " ", text).strip()


class SourceText:
    """Cleaned page text. `flat` has the same length as `text`, with line breaks as spaces."""

    def __init__(self, raw: str) -> None:
        self.text = clean(raw)

    @cached_property
    def flat(self) -> str:
        return self.text.replace("\n", " ")

    def find(self, quotation: str) -> list[tuple[int, int]]:
        """Every place the quotation occurs as whole words. A cut number or word is not a quotation."""
        wanted = clean(quotation).replace("\n", " ")
        if not wanted:
            return []
        left = r"(?<!\w)(?<!\d[.,])" if wanted[0].isalnum() else ""
        right = r"(?!\w)(?![.,]\d)" if wanted[-1].isalnum() else ""
        return [m.span() for m in re.finditer(left + re.escape(wanted) + right, self.flat)]

    def _is_boundary(self, i: int) -> bool:
        """Whether the separator at `i` ends a sentence. A line break does, unless the text runs on in lower case."""
        after = self.text[i + 1: i + 2]
        if self.text[i] == "\n":
            return not after.islower()
        if self.text[i] != " " or self.text[i - 1: i] not in (".", "!", "?"):
            return False
        return not after.islower() and not _ABBREVIATION.search(self.text[max(0, i - 8): i])

    def sentence(self, start: int, end: int) -> tuple[int, int]:
        """The sentence, or the page block, around a span."""
        while start > 0 and not self._is_boundary(start - 1):
            start -= 1
        while end < len(self.text) and not self._is_boundary(end):
            end += 1
        return start, end

    def line_before(self, pos: int) -> str:
        """The last line that ends before the line of `pos`."""
        cut = self.text.rfind("\n", 0, pos)
        return self.text[self.text.rfind("\n", 0, cut) + 1: cut] if cut > 0 else ""

    def line_after(self, pos: int) -> str:
        cut = self.text.find("\n", pos)
        if cut < 0:
            return ""
        end = self.text.find("\n", cut + 1)
        return self.text[cut + 1: end if end >= 0 else len(self.text)]
