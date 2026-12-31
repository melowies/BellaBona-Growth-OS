"""People with a title, as the page itself shows them. Used to propose people by rule, and to correct a claim whose
title the model worded differently ("member of the board" for "Board: ..."). Everything found here is only a proposal:
app/research/people.py judges it like any other claim."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.research.claims import ProposedClaim
from app.research.documents import SourceDocument
from app.research.people import _DEGREE, _NAME_PART, _NO_ROLE, _NOT_PERSON, RELEVANT_TITLE, looks_like_person
from app.research.personas import persona_of

MAX_PER_PAGE = 40
_NAME = re.compile(rf"(?<![\w.]){_DEGREE}*{_NAME_PART}(?:[ \t]+(?:von|van|de|der|zu|den|el|al|di|da|{_NAME_PART})){{1,3}}(?![\w])")
# "Geschäftsführer:", "Vertreten durch den Vorstand", "Managing Directors" in front of names.
_LABEL = re.compile(
    r"(?<![\w\-])(?P<title>(?:(?:[Aa]lleinige[rn]?|[Gg]eschäftsführende[rn]?|[Vv]ertretungsberechtigte[rn]?)\s+)?"
    r"(?:Geschäftsführ(?:er(?:in|innen)?|ung)|Geschäftsleitung|Vorstand|Gesellschafter(?:in|innen)?|Inhaber(?:in)?"
    r"|GESCHÄFTSFÜHR(?:ER(?:IN)?|UNG)|VORSTAND|INHABER(?:IN)?|Managing [Dd]irectors?|CEO|CFO|COO|GF"
    r"|Personalleit(?:er(?:in)?|ung)|Leitung [A-ZÄÖÜ][\w&]+(?: (?:&|und) [A-ZÄÖÜ][\w&]+)?))"
    r"(?![\w\-])(?=[ \t]*[:\n]|[ \t]+(?:Dr|Dipl|Prof|[A-ZÄÖÜ][a-zäöüß]+ [A-ZÄÖÜ]))")
_GAP = re.compile(r"[ \t]*:?\s*")
_LIST_BREAK = re.compile(r"\s*(?:,|;|\||·|•|/|&|\bund\b|\band\b|\n)\s*")
_BRACKET = re.compile(r"\s*\([^()\n]{1,60}\)")
_TITLE_END = re.compile(r"\s*(?:\||•|·|\bTel\b|\bTelefon|\bE-?Mail|\[removed\]).*$", re.IGNORECASE)


@dataclass(frozen=True)
class TitledPerson:
    name: str
    title: str
    start: int  # of the passage that shows both
    end: int


def _relevant(title: str) -> bool:
    if _NO_ROLE.search(title) or any(_person(m.group()) for m in _NAME.finditer(title) if not persona_of(m.group())):
        return False  # "Jan Beispiel – Geschäftsführung" is another person with a title
    return RELEVANT_TITLE.search(title) is not None or persona_of(title) is not None


def _person(text: str) -> bool:
    shouted = re.search(r"(?<![\w.])[A-ZÄÖÜ]{3,}(?!\w)", text) and re.search(r"[A-ZÄÖÜ][a-zäöüß]", re.sub(_DEGREE, "", text))
    label = re.search(r"\b(?:[A-ZÄÖÜ][a-zäöüß]+(?:ige|iche|ische|ende|rte|ete)|Unsere?|Ihre?|Die|Der|Das|The|Our|Mehr|Alle|Weitere)\b", text)  # "Zuständige Kammer"
    return looks_like_person(text) and not RELEVANT_TITLE.search(text) and not shouted and not label


def _after_label(text: str) -> list[TitledPerson]:
    found = []
    for label in _LABEL.finditer(text):
        at = _GAP.match(text, label.end()).end()
        for _ in range(12):
            name = _NAME.match(text, at)
            if not name or not _person(name.group()):
                break
            own = re.match(r"[ \t]*[,|–][ \t]*([^,|\n]{2,80})", text[name.end():])
            if own and "\n" in text[label.end(): name.start()] and _relevant(own[1]):
                break  # "Leitung Personal / Ole Probe, Einkaufsleiter": the next person has a title of their own
            found.append(TitledPerson(name.group().strip(), label["title"], label.start(), name.end()))
            at = name.end()
            bracket = _BRACKET.match(text, at)
            at = bracket.end() if bracket else at
            link = _LIST_BREAK.match(text, at)
            if not link:
                break
            at = link.end()
    return found


def _beside_name(text: str) -> list[TitledPerson]:
    """"Anna Muster, Geschäftsführerin", or the title on the line below the name."""
    found = []
    offset = 0
    lines = text.split("\n")
    for i, line in enumerate(lines):
        start, offset = offset, offset + len(line) + 1
        name = _NAME.match(line) if len(line) <= 200 else None
        if not name or not _person(name.group()):
            continue
        rest = line[name.end():]
        inline = re.match(r"\s*(?:[,|–·•:(]|-(?=\s))\s*(?P<title>[^|()\n]{2,80})", rest)
        if inline:
            title = _TITLE_END.sub("", inline["title"]).strip(" ,.;")
            if _relevant(title) and len(title.split()) <= 10:
                at = start + name.end() + inline.start("title")
                found.append(TitledPerson(name.group().strip(), title, start, at + len(title)))
        elif not rest.strip(" ,") and i + 1 < len(lines):
            title = _TITLE_END.sub("", lines[i + 1]).strip(" ,;")
            if 2 <= len(title) <= 90 and _relevant(title) and not re.search(r"[.!?:]$", title):
                at = offset + lines[i + 1].index(title)
                found.append(TitledPerson(name.group().strip(), title, start, at + len(title)))
    return found


def titled_people(document: SourceDocument) -> list[TitledPerson]:
    text = document.source.text
    unique: dict[tuple[str, str], TitledPerson] = {}
    for person in (*_after_label(text), *_beside_name(text)):
        if len(person.name) <= 60 and not _NOT_PERSON.search(person.name):
            unique.setdefault((person.name, person.title.lower()), person)
    return list(unique.values())[:MAX_PER_PAGE]


def with_title_of_page(claim: ProposedClaim, document: SourceDocument) -> ProposedClaim:
    """The person of a claim with the title the page gives them. Only if the page gives exactly one, because code cannot
    choose between two roles."""
    found = [p for p in titled_people(document) if core_name(p.name) == core_name(claim.value)]
    if len({p.title.lower() for p in found}) != 1:
        return claim
    person = found[0]
    return claim.model_copy(update={"value": person.name, "detail": person.title, "quotation": document.source.text[person.start: person.end]})


def core_name(name: str) -> str:
    """The name without academic degrees, for comparing two mentions."""
    return " ".join(re.sub(_DEGREE, " ", name).split()).lower()
