"""Employee counts: does the quotation state this number, for this company, this place, this scope and today?"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.discovery.employees import _COUNTRIES, _NOT_ONE_SITE, classify_scope, count_rejection
from app.discovery.normalize import fold_german
from app.discovery.website import _OWN_NUMBER_BEFORE, _SPACED_NUMBER
from app.research.attribution import _GROUP_CUE, _mentions, is_own_mention, names_the_company, organisations, owner_problem, parent_doubt, same_town
from app.research.claims import CompanyContext, Site
from app.research.documents import SourceDocument
from app.research.frames import about_the_company, states_headcount
from app.research.text import SourceText

Problem = tuple[str, str]  # (failed check, reason)

_NUMBER = rf"(?:(?<![\d.,])\d{{1,3}}(?:[.,]\d{{3}})+(?![\d]|[.,]\d)|{_SPACED_NUMBER}|(?<![\d.,])\d{{1,6}}(?![\d]|[.,]\d))"
_STAFF = (
    r"(?:Mitarbeiter(?:[:*_]?innen|Innen)?n?|Mitarbeitenden?|Beschäftigten?|(?:Fest)?[Aa]ngestellten?|Arbeitnehmer(?:[:*_]?innen)?n?"
    r"|Kolleg(?:en|innen|[:*_]innen)|Köpfen?|Fachkräften?|employees|colleagues|staff(?: members)?|team members)(?!\w)"
)
_PEOPLE = r"(?:Menschen|Personen|Leuten?|people)(?!\w)"
# "75 Jahre Erfahrung Qualifizierte Mitarbeiter": the number counts the years.
_YEARS_FOLLOW = r"(?!\s*\+?\s*(?:Jahren?|years?|Monaten?|months?)\b)"
_COUNTED = re.compile(rf"(?P<num>{_NUMBER}){_YEARS_FOLLOW}\s*\+?\s*(?:[a-zäöüß\-]+,?\s+){{0,3}}(?P<unit>{_STAFF}|{_PEOPLE})", re.IGNORECASE)
_LABELLED = re.compile(
    r"(?:(?:Mitarbeiter|Beschäftigten|Personal)(?:zahl|anzahl|stand)?(?:/-?innen|[:*_]innen)?|(?:An)?zahl der (?:Mitarbeiter\w*|Mitarbeitenden|Beschäftigten)"
    r"|Mitarbeitende|Beschäftigte|Belegschaft|employees|headcount)"
    rf"(?:\s+\([^)]{{1,30}}\)|\s+(?:am|in|im|weltweit)[^:\n]{{0,30}})?\s*:\s*(?:ca\.|circa|rund|etwa|über|knapp|>|~)?\s*(?P<num2>{_NUMBER})", re.IGNORECASE)
# "Mitarbeiterzahl / über 600", as in the fact box of an encyclopedia: the label stands alone above the number.
_LABEL_ABOVE = re.compile(
    rf"(?:Mitarbeiter(?:zahl|anzahl|[:*_]?innen)?|Mitarbeitende|Beschäftigte|Anzahl (?:der )?(?:Mitarbeiter|Mitarbeitenden|Beschäftigten)|Number of employees|Employees)"
    rf"[ ]*\n[ ]*(?:ca\.|circa|rund|etwa|über|mehr als|more than|over|about|>|~)?[ ]*(?P<num>{_NUMBER})[ ]*\+?[ ]*(?:\(.{{1,40}}\)[ ]*)?(?=\n|$)", re.IGNORECASE)
_NAMED_TEAM = re.compile(rf"(?:Team|Belegschaft|Mannschaft|workforce|staff)\s+(?:von|aus|of)\s+(?:\w+\s+)?(?P<num3>{_NUMBER})(?!\s*\w*jahr)", re.IGNORECASE)
_ELLIPTIC = re.compile(rf"\b(?:davon|sind es|waren es|of (?:them|whom|which))\s+(?:\w+\s+)?(?P<num4>{_NUMBER})(?!\s*(?:%|Prozent|percent))", re.IGNORECASE)
_WORK = re.compile(r"beschäftig|arbeite|tätig|employ|\bwork|team|belegschaft", re.IGNORECASE)

_LIMIT = re.compile(r"\b(?:pro|je|jede[rnms]?|per|bis zu|bis|ab|mindestens|maximal|weniger als|unter|up to|at least|fewer than|less than|<)\s*$", re.IGNORECASE)
_CHANGE = re.compile(
    r"\b(?:um|by)\s+(?:\w+\s+)?$|\bweitere[nr]?\s+(?:\w+\s+)?$|\b(?:additional|another|further)\s+$|\bzusätzliche?n?\s+$", re.IGNORECASE)
_NEW = re.compile(r"\b(?:neue[nr]?|zusätzliche[nr]?|weitere[nr]?|new|additional)\b", re.IGNORECASE)
_HIRING = re.compile(r"\b(?:suchen|gesucht|einstellen|eingestellt|einzustellen|hire|hiring|recruit\w*)\b", re.IGNORECASE)
_PLANNED = re.compile(
    r"\b(?:soll(?:en)?|werden wir|wird\b[^.]{0,60}\b(?:beschäftigen|arbeiten|haben)|wollen|möchten|geplant\w*|(?-i:planen)|ziel|künftig|zukünftig|platz für|raum für"
    r"|will (?:employ|have|be)|plan(?:s|ned)? to|space for|room for|capacity|kapazität|ausgelegt|arbeitsplätze für)\b", re.IGNORECASE)
_SERVED = re.compile(
    r"\b(?:schulen|trainieren|versorgen|betreuen|beraten|vermitteln|überlassen|train(?:ed)?|serve[sd]?|support(?:ed)?)\s+(?:\w+\s+){0,2}$"
    r"|\b(?:für|for)\s+(?:\w+\s+){0,2}$|\b(?:Ihre[nmrs]?|your)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)
_SERVED_AFTER = re.compile(r"\b(?:geschult|trainiert|versorgt|betreut|beraten|vermittelt|überlassen|trained|served|supported)\b", re.IGNORECASE)
_SEASONAL = re.compile(r"\bin der (?:haupt)?saison\b|\bsaison(?:al|kräfte|arbeit)\w*|\bseasonal|\bin spitzenzeiten|\bpeak season", re.IGNORECASE)
_PART = re.compile(
    r"\b(?:im|in der|in unserem|in unserer|der|des|unseres|unserer)\s+(?:\w+\s+)?(?:Abteilung|Bereich\w*|Vertrieb\w*|Produktion|Fertigung|Entwicklung|Verwaltung|IT|Logistik|Außendienst\w*|Innendienst\w*"
    r"|Service|Kundendienst|Forschung|Konstruktion|Montage|Einkauf)(?![\w\-])|\baus (?:dem|der|unserem|unserer) (?:Vertrieb|Produktion|Fertigung|Entwicklung|Verwaltung|Logistik|Service|Einkauf|Außendienst|Innendienst|Abteilung)\b|\bin (?:sales|production|development|engineering|research|the department)\b"
    r"|\b(?:leitet|führt|verantwortet|leads?|manages?|heads?)\b[^.]{0,40}\b(?:team|abteilung|department)\b"
    r"|\b(?:Außendienst|Innendienst|Vertriebs|Service|Produktions|Büro)mitarbeiter", re.IGNORECASE)
# "35 Mitarbeiter mit Schwerbehinderung", "bilden 30 Mitarbeiter aus", "bei unserem Lieferanten"
_PROPERTY = re.compile(r"\s+(?:mit|in|with|on)\s+(?:\w+\s+){0,2}?(?:\w*behinderung\w*|migrations\w*|teilzeit|elternzeit|altersteilzeit|kurzarbeit|ausbildung|disabilit\w*|part-?time|parental leave)\b", re.IGNORECASE)
_TRAINED = re.compile(r"\bbild(?:en|et)\b[^.]*\baus\b", re.IGNORECASE)
_AT_OTHERS = re.compile(r"\b(?:bei|beim|of|at)\s+(?:unsere[mnrs]?|einem|our|a)?\s*(?:lieferant\w*|zulieferer\w*|partner\w*|dienstleister\w*|kunden?|auftraggeber\w*|suppliers?|customers?|clients?|contractors?)\b", re.IGNORECASE)
_SUBSET = re.compile(r"\b(?:davon|darunter|of (?:them|whom|which)|including)\b", re.IGNORECASE)
_PAST_VERB = re.compile(
    r"\b(?:beschäftigten|beschäftigte|arbeiteten|zählten?|hatten?|waren|umfasste|employed|had|were|worked|zeitweise|damals|seinerzeit|einst|ehemals|früher|formerly)\b")
_NOW = re.compile(
    r"\b(?:heute|aktuell\w*|derzeit|momentan|gegenwärtig|mittlerweile|inzwischen|zurzeit|jetzt|today|currently|now|nowadays)\b", re.IGNORECASE)
_YEAR = re.compile(r"(?<![\d.,\-/])(1[6-9]\d\d|20\d\d)(?![\d]|[.,]\d)")
_FOUNDING = re.compile(
    r"(?:\bseit(?:\s+dem\s+jahre?)?|gegründet\w*|gründung\w*|gründete\w*|since|founded|established|est\.|anno|geschichte|tradition|bestehen)\W*(?:\w+\W+){0,3}$", re.IGNORECASE)
_FOUNDED_AFTER = re.compile(r"^\W*(?:\w+\W+){0,5}?(?:gegründet|gründete|founded|established|entstand)", re.IGNORECASE)

# "Rund 2000 Automaten" is no year.
_COUNTED_THING = re.compile(r"\b(?:rund|etwa|circa|ca\.|über|mehr als|knapp|davon|about|around|over|more than)\s*$", re.IGNORECASE)
_OPENS_WITH_YEAR = re.compile(r"\W*(?:1[6-9]|20)\d\d\b")
_FOUNDING_TILE = re.compile(r"\W*(?:(?:year |jahr der )?(?:gegründet|gründung|founded|established|founding)|(?:firmen|unternehmens)gründung|gründungsjahr|since|seit)(?:\s+(?:in|im)\s+[\wäöüß\-]+)?\W*", re.IGNORECASE)

_SITE_CUE = re.compile(
    r"\b(?:am|an unserem|in unserem|im|in unserer|in der|at our|at the|unser(?:em)?)\s+(?:\w+\s+){0,2}?"
    r"(?:Hauptsitz|Firmensitz|Stammsitz|Stammwerk|Hauptwerk|Werk|Zentrale|Firmenzentrale|Unternehmenszentrale|Hauptverwaltung|Head Office|headquarters|plant)\b", re.IGNORECASE)
# "Unser Firmensitz ist Musterdorf bei Musterstadt", "im fränkischen Musterdorf bei Musterstadt": the town is Musterdorf.
_SEAT = re.compile(
    r"(?:\b[Uu]nser(?:em)?\s+(?:Hauptsitz|Firmensitz|Stammsitz|Stammwerk|Standort|Werk)\s+(?:ist|liegt in|ist in|befindet sich in)\s+|\b[Ii]m\s+[a-zäöüß]+en\s+)"
    r"(?P<town>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)*)\s+(?:bei|b\.|nahe)\s+[A-ZÄÖÜ][a-zäöüß\-]+")
_PLACE = re.compile(
    r"\b(?:in|bei|aus|at|near|Standort(?: in)?|Werk(?: in)?|Hauptsitz(?: in)?|Firmensitz(?: in)?|Zentrale(?: in)?|zentrale in|Head Office(?: in)?|Niederlassung(?: in)?)\s+"
    r"(?P<town>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)*(?:\s+(?:am|an der|bei|b\.|i\.d\.|ob der|im)\s*[A-ZÄÖÜ][a-zäöüß.]+)?)"
    r"(?:\s*(?:,|und|and|&)\s*(?P<second>[A-ZÄÖÜ][a-zäöüß]+)(?![\w ]*\b(?:arbeiten|beschäftig))?)?")
# "An unserem Musterstädter Firmensitz" names a town as well.
_TOWN_ADJECTIVE = re.compile(
    r"\b(?P<town>[A-ZÄÖÜ][a-zäöüß\-]{2,})er\s+(?:Standort|Hauptsitz|Firmensitz|Stammsitz|Stammwerk|Hauptwerk|Werk|Zentrale|Hauptverwaltung|Niederlassung|Büro)\b")
# "In Musterstadt beschäftigen wir ..." is not company-wide, "Familienbetrieb in Musterstadt mit ..." is.
_WORK_IN_TOWN = re.compile(
    r"\b(?:[Bb]eschäftig(?:en|t)|[Aa]rbeiten|employs?)\s+(?:(?:wir|bei uns|für uns|heute|aktuell|derzeit|allein)\s+)*in\s+[A-ZÄÖÜ][\w\-]+"
    r"|\b[Ii]n\s+[A-ZÄÖÜ][\w\-]+\s+(?:beschäftig(?:en|t)|arbeiten|sind)\b")
_SITE_SUBJECT = re.compile(
    r"^\W*(?:[Dd]er|[Dd]as|[Dd]ie|[Uu]nsere?|[Tt]he|[Oo]ur)\s+(?:[a-zäöü]+\s+)?(?:Standort|Werk|Niederlassung|Filiale|Zweigstelle|Produktion|site|plant|branch)\b[^.;]*?\b(?:beschäftigt|hat|zählt|umfasst|employs|has)\b")
_SITE_HEADING = re.compile(
    r"\b(?:Standort|Werk|Niederlassung|Zentrale)(?: in)? (?P<town>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)*)|\b\d{5} (?P<town2>[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)*)")
_NOT_A_TOWN = {
    "vollzeit", "teilzeit", "summe", "europa", "europe", "zahlen", "form", "sachen", "zukunft", "familienhand", "verwaltung",
    "produktion", "entwicklung", "standorte", "standorten", "bayern", "franken", "mittelfranken", "nordbayern", "uns", "ihnen", "total", "full", "house",
}
_WIDE = re.compile(r"weltweit|worldwide|global|international|\d+ (?:ländern|countries)|deutschlandweit|bundesweit|in deutschland|in germany", re.IGNORECASE)
_CLAIMED = {"site": "location", "region": "regional", "country": "germany", "worldwide": "global", "company": "unspecified"}
CLAIMED_SCOPES = {scope: word for word, scope in _CLAIMED.items()}  # the way back, for a stored finding
MAX_AGE_YEARS = 2
MAX_SENTENCE = 1_500  # longer text without an end of a sentence is no statement
# "Mitarbeiter: 50 Nationen", "Belegschaft: 45 % Frauen": the number counts something else. After a label only the end
# of the line, punctuation, staff or a place may follow.
_OTHER_UNIT = re.compile(
    r"[ \t]*(?:%|(?:Prozent|percent|Jahren?|years)\b|(?!(?:Mitarb|Besch|Angest|Kolleg|Person|Mensch|Köpf|FTE|Vollz|Teilz|Employees|People|Staff)\w*|Stand\b)[A-ZÄÖÜ][\wäöüß\-]+(?!\w*[ \t]*:))")
_FIGURES_HEADING = re.compile(r"\b(?:daten|zahlen|fakten|facts|figures|auf einen blick)\b", re.IGNORECASE)
_WHERE_LINE = re.compile(r"in deutschland|deutschlandweit|bundesweit|in germany|weltweit|worldwide", re.IGNORECASE)
_NETWORK = re.compile(r"\b\w*(?:netzwerk|network)(?:e[sn]?|s)?\b", re.IGNORECASE)
_OUTSIDERS = re.compile(r"\b(?:extern|ehrenamt|freiberuf|freelance|external|volunteer)\w*|\bfreie[nr]?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Mention:
    value: int
    start: int  # of the number
    num_end: int
    end: int  # of the whole expression
    people_only: bool = False


@dataclass(frozen=True)
class HeadcountCheck:
    problem: Problem | None
    scope: str | None = None
    place: str | None = None
    site: Site | None = None
    as_of: str | None = None
    place_from: str | None = None  # words outside the quotation that say which town "am Standort" means


def parse_count(value: str) -> int | None:
    """"rund 1.200" is 1200. None unless the text contains exactly one whole number."""
    match = re.fullmatch(r"\D*?(\d{1,3}(?:[.,'\s]\d{3})+|\d+)\D*", value.strip())
    return int(re.sub(r"\D", "", match.group(1))) if match else None


def mentions(text: str) -> list[Mention]:
    """Every number that counts people at work. `text` is flat: no line breaks."""
    found: dict[int, Mention] = {}
    for pattern, group in ((_COUNTED, "num"), (_LABELLED, "num2"), (_NAMED_TEAM, "num3"), (_ELLIPTIC, "num4")):
        for m in pattern.finditer(text):
            start, end = m.span(group)
            digits = text[start:end]
            if re.search(r"\s", digits) and _OWN_NUMBER_BEFORE.search(text[max(0, start - 25): start]):
                start, digits = end - 3, digits[-3:]  # "Halle 3 250 Mitarbeiter": two neighbouring numbers
            if re.search(r"\b(?:Geschäftsjahr|im Jahre?|Stand|fiscal year)\s*$", text[max(0, start - 20): start], re.IGNORECASE):
                continue  # "Geschäftsjahr 2025 / Beschäftigte / > 960"
            unit = m.groupdict().get("unit") or ""
            found.setdefault(end, Mention(
                int(re.sub(r"\D", "", digits)), start, end, m.end(), bool(re.fullmatch(_PEOPLE, unit, re.IGNORECASE))))
    return [found[k] for k in sorted(found)]


def labelled_above(text: str) -> list[Mention]:
    """Numbers under a label of their own line. `text` keeps its line breaks. Where numbers stand above their labels
    ("500 / Mitarbeiter / 40 / Standorte") the label belongs to the number above it, so nothing is read."""
    found = []
    for m in _LABEL_ABOVE.finditer(text):
        start_of_line = m.start() == 0 or text[m.start() - 1] == "\n"
        above = text[: m.start()].rstrip().rsplit("\n", 1)[-1]
        if re.match(r"\s*\n[^\w\n]*\d[\d.,]*[^\w\n]*(?:\n|$)", text[m.end():]):
            continue  # several numbers below one label are a table, usually by year
        if start_of_line and not re.fullmatch(r"\W*(?:(?:ca\.?|rund|über|mehr als)\s*)?[\d.,]+\s*(?:%|\+|Mio\.?|€|Jahre)?\W*", above):
            found.append(Mention(int(re.sub(r"\D", "", m["num"])), *m.span("num"), m.end("num")))
    return found


def _clause(text: str, mention: Mention, others: list[Mention]) -> str:
    """The part of a sentence that belongs to one number: "am Standort 1.200, weltweit 8.500" are two statements."""
    start, end = 0, len(text)
    for other in others:
        if other.end <= mention.start:
            start = max(start, _split(text, other.end, mention.start))
        elif other.start >= mention.end:
            end = min(end, _split(text, mention.end, other.start))
    return text[start:end]


def _split(text: str, a: int, b: int) -> int:
    cuts = [a + m.start() for m in re.finditer(r"[,;:–(]|\s-\s|\b(?:und|and|sowie|davon|while|während)\b", text[a:b])]
    if not cuts:
        return a
    return cuts[0]


_WORLD = re.compile(
    r"\bin\s+(?:\w+\s+){0,3}\d+\+?\s+(?:\w+\s+)?(?:Ländern|Staaten|countries|nations)\b|all over the world|auf der ganzen Welt|aller Welt|across (?:the world|\d+ countries)", re.IGNORECASE)
_REGIONS = re.compile(r"\b(?:zwei|drei|vier|fünf|mehreren|\d+)\s+(?:\w+\s+)?(?:Metropol)?regionen\b", re.IGNORECASE)
_BIG_EMPLOYER = re.compile(r"\bArbeitgeber\w*\s+(?:in\s+)?(?:der|unserer)\s+Region\b", re.IGNORECASE)


# "Internationale Kunden" says nothing about where the staff works, and "Worldwide" can be part of a name.
_LOOSE = re.compile(
    r"\b(?:[Gg]lobale[nrms]?|[Ii]nternational\w*)\b"
    r"|(?<!mployees )(?<!eople )(?<!olleagues )(?<!taff )(?<=[a-z] )Worldwide\b")


# "am Hauptsitz in Musterstadt, Deutschland" is an address, not a count for the country
_TOWN_IN_GERMANY = re.compile(r"(\bin\s+[A-ZÄÖÜ][\wäöüß\-]+(?:\s+[A-ZÄÖÜ][\wäöüß\-]+)?),\s+(?:Deutschland|Germany)\b")


def _scope(text: str) -> str:
    text = _LOOSE.sub("", _TOWN_IN_GERMANY.sub(r"\1", text) if _SITE_CUE.search(text) else text)
    text = _BIG_EMPLOYER.sub("Arbeitgeber", text)  # where the employer matters, not where its people work
    # Folded as well, because the country list is written without umlauts.
    scope = "global" if _WORLD.search(text) or classify_scope(fold_german(text)) == "global" else classify_scope(text)
    if scope == "regional" and _REGIONS.search(text):
        scope = "unspecified"
    if scope == "germany" and re.search(r"\b(?:Germany|Deutschland)\b[^.]{0,40}?\b(?:and|und|sowie|,)\s+(?:in\s+)?(?:North America|Nordamerika|USA|the US|Asia|Asien|China|Europe|Europa)\b", text):
        scope = "global"
    if scope == "unspecified" and _SITE_SUBJECT.search(text) and len(_places(text)) == 1:
        scope = "location"  # "Der Standort in Musterstadt beschäftigt ..."
    if scope in ("unspecified", "regional") and _SITE_CUE.search(text) and not _NOT_ONE_SITE.search(text):
        scope = "location"
    if scope == "location":
        for place in _places(text):
            if fold_german(place) in _COUNTRIES:
                return "germany" if fold_german(place) in ("deutschland", "germany") else "global"
    return scope


def _places(text: str) -> list[str]:
    text = _TOWN_IN_GERMANY.sub(r"\1", text)
    seats = list(_SEAT.finditer(text))
    out: list[str] = [m["town"] for m in seats]
    for m in _PLACE.finditer(text):
        if any(s.start() < m.end() and m.start() < s.end() for s in seats):
            continue
        out += [p for p in (m["town"], m["second"]) if p and fold_german(p) not in _NOT_A_TOWN]
    out += [m["town"] for m in _TOWN_ADJECTIVE.finditer(text) if m["town"].lower() not in ("uns", "unser", "dies")]
    return list(dict.fromkeys(out))


_NUMBER_LINE = re.compile(r"\W*(?:(?:ca\.?|rund|über|mehr als|knapp|more than|over)\s*)?\d[\d.,]*\s*(?:%|\+|€)?\W*", re.IGNORECASE)
_YEAR_LINE = re.compile(r"\W*(?:1[6-9]|20)\d\d\W*")
_FOUNDED_LABEL = re.compile(r"gegründet|gründung|founded|established", re.IGNORECASE)
_UNIT_LABEL = re.compile(r"(?:Mio|Mrd|Tsd|Millionen|Milliarden|million|billion|Jahren?|years)\b", re.IGNORECASE)  # "10,2 / Mrd. Euro Bilanzsumme"


@dataclass(frozen=True)
class Tiles:
    """A row of fact tiles, each with a number and a label on lines of their own."""

    label_below: bool  # proven, not only likely
    heading: str = ""  # the line above the first number, if the labels stand below
    heading_at: int = -1


def tiles_around(source: SourceText, mention: Mention) -> Tiles:
    """Whether the labels stand below the numbers. "Kunden / 500 / Mitarbeiter / 40" can be read both ways; the row says
    it if it starts with a number and ends with a label, or if one of its labels fits only the number above it."""
    text = source.text
    lines, at = [], text.rfind("\n", 0, mention.start) + 1
    for m in re.finditer(r"[^\n]+", text[max(0, at - 1500): at + 1500]):
        if re.search(r"\w", m.group()):  # "1000 / + / Mitarbeiter": a sign on a line of its own belongs to the number
            lines.append((max(0, at - 1500) + m.start(), m.group()))
    here = next((n for n, (start, _) in enumerate(lines) if start == at), None)
    if here is None or not _NUMBER_LINE.fullmatch(lines[here][1]):
        return Tiles(False)

    def is_number(n: int) -> bool:
        return _NUMBER_LINE.fullmatch(lines[n][1]) is not None

    def is_label(n: int) -> bool:
        return not is_number(n) and len(lines[n][1]) <= 60 and lines[n][1].rstrip()[-1] not in ".!?:"

    first = last = here
    while first >= 2 and is_label(first - 1) and is_number(first - 2):
        first -= 2
    while last + 2 < len(lines) and is_label(last + 1) and is_number(last + 2):
        last += 2
    label_above = first > 0 and is_label(first - 1) and not _FIGURES_HEADING.search(lines[first - 1][1])
    label_last = last + 1 < len(lines) and is_label(last + 1)
    below, above = not label_above and label_last, label_above and not label_last
    for n in range(first, last + 1, 2):
        under, over = lines[n + 1][1] if n < last or label_last else "", lines[n - 1][1] if n > first or label_above else ""
        below |= _UNIT_LABEL.match(under) is not None
        above |= _UNIT_LABEL.match(over) is not None and n == first
        if _YEAR_LINE.fullmatch(lines[n][1]) and bool(_FOUNDED_LABEL.search(under)) != bool(_FOUNDED_LABEL.search(over)):
            below, above = below or bool(_FOUNDED_LABEL.search(under)), above or bool(_FOUNDED_LABEL.search(over))
    if not below or above:
        return Tiles(False)
    return Tiles(True, *((lines[first - 1][1], lines[first - 1][0]) if first else ()))


def _tile_problem(document: SourceDocument, mention: Mention) -> Problem | None:
    """Fact tiles put the label above or below the number. "Kunden / 500 / Mitarbeiter / 40" cannot be read safely."""
    text = document.source.text
    if "\n" not in text[mention.start: mention.end] or tiles_around(document.source, mention).label_below:
        return None
    before, after = document.source.line_before(mention.start), document.source.line_after(mention.end)
    number_line = re.compile(r"[^\w]*(?:ca\.?|rund|über|>)?\s*[\d.,]+\s*\W*")
    label_above = bool(before) and not _FIGURES_HEADING.search(before) and not number_line.fullmatch(before) and len(before) <= 40 and before[-1] not in ".!?:"
    if label_above and number_line.fullmatch(after or "x"):
        return "value", "the number stands between two labels, so it is unclear which one it belongs to"
    return None


# "Hier arbeiten 850 Mitarbeiter": the sentence means one site, and the text in front of it says which.
_THIS_SITE = re.compile(
    r"\b[Hh]ier\s+(?:arbeiten|sind|beschäftigen|entwickeln|fertigen|produzieren)\b|\b(?:[Aa]m|[Aa]n (?:diesem|dem|unserem))\s+Standort\b(?!\s+(?:in\s+)?[A-ZÄÖÜ])"
    r"|\b(?:[Aa]t|[Oo]n) this (?:site|location|office)\b|\bwork here\b")
_ON_THE_SPOT = re.compile(r"\s*(?:\(\s*)?(?:vor Ort|on[- ]site)\b", re.IGNORECASE)
_WELCOME = re.compile(r"\bwillkommen\b[^.!?]*\b(?:Standort|Niederlassung|Büro|Geschäftsstelle|Kanzlei|Werk)\b", re.IGNORECASE)
_SITE_NOUN = re.compile(r"standort|niederlassung|\bwerk\b|sitz\b|zentrale\b|\bbüro\b|geschäftsstelle|\bplant\b|\boffice\b|\bsite\b", re.IGNORECASE)


@dataclass(frozen=True)
class Antecedent:
    town: str
    start: int  # of the words that name it, -1 if they stand in the title of the page
    words: str


def antecedent(document: SourceDocument, mention: Mention, company: CompanyContext) -> Antecedent | None:
    """The one town a statement about "this site" refers to, or None if the text leaves a choice."""
    source = document.source
    s, e = source.sentence(mention.start, mention.end)
    if e - s > MAX_SENTENCE:
        return None
    if _ON_THE_SPOT.match(source.flat, mention.end):
        tiles = tiles_around(source, mention)
        towns = _places(tiles.heading) if tiles.label_below else []
        own = len(towns) == 1 and (names_the_company(tiles.heading, company) or _SITE_NOUN.search(tiles.heading))
        return Antecedent(towns[0], tiles.heading_at, tiles.heading) if own and _is_place(source, towns[0], company) else None
    own_words = source.flat[s:e]
    refers = _THIS_SITE.search(own_words) is not None
    if _places(own_words):
        return None
    at = s
    for n in range(3):
        if at <= 1:
            break
        b, end = source.sentence(at - 2, at - 2)
        text = source.flat[b:end]
        towns = [t for t in _places(text) if fold_german(t) not in _COUNTRIES]
        if towns:
            says_whose = names_the_company(text, company) or _SITE_NOUN.search(text)
            if len(towns) > 1 or not says_whose or not (refers or n == 0 and _WELCOME.search(text)) or not _is_place(source, towns[0], company):
                return None
            titled = _places(document.title)
            if len(titled) == 1 and not same_town(titled[0], towns[0]):
                return None  # the page is about another site than the one in front
            return Antecedent(towns[0], b, text.strip())
        at = b
    if not refers:
        return None
    # A press release about one site: its title names the site, and the text in front names no other town.
    towns = _places(document.title)
    if len(towns) != 1 or not _SITE_NOUN.search(document.title) or not _mentions(document.title, company):
        return None
    if not _is_place(source, towns[0], company) and not _is_place(SourceText(document.title), towns[0], company):
        return None
    before = source.flat[max(0, s - 1500): s]
    if any(not same_town(t, towns[0]) and _is_place(source, t, company) for t in _places(before)):
        return None
    return Antecedent(towns[0], -1, document.title)


def _is_heading(words: str) -> bool:
    """"Standort Musterstadt" on a line of its own above the sentence: the page itself says which site follows."""
    return len(words) <= 60 and "\n" not in words and words.rstrip()[-1:] not in ".!?:;"


def _is_place(source: SourceText, town: str, company: CompanyContext) -> bool:
    """"in Leidenschaft" is no town. The page has to show it as one: with a postcode or as the name of a site."""
    return any(same_town(town, x.town) for x in company.sites) or re.search(
        rf"\b\d{{4,5}} {re.escape(town)}\b|\b(?:Standorts?|Werke?s?|Niederlassung|Zweigniederlassung|Hauptsitz|Firmensitz|Sitz|zentrale|Zentrale|Büro)(?: in)? {re.escape(town)}\b|\b{re.escape(town)}er Unternehmen\b", source.flat) is not None


def _time(document: SourceDocument, s: int, e: int, mention: Mention) -> tuple[Problem | None, str | None]:
    """(problem, year of the number). Founding years do not date a headcount."""
    text = document.source.flat[s:e]
    at = mention.start - s
    now_year = document.retrieved_at.year
    now = [m.start() for m in _NOW.finditer(text) if m.start() < at + 60]
    years, from_heading = [], False
    for m in _YEAR.finditer(text):
        if mention.start - s <= m.start() < mention.num_end - s:
            continue
        if _FOUNDING.search(text[: m.start()]) or _FOUNDED_AFTER.search(text[m.end():]):
            continue
        if _COUNTED_THING.search(text[: m.start()]):
            continue
        if any(m.end() <= n < at for n in now):  # "1990 noch zu dritt, heute 140 Mitarbeiter"
            continue
        years.append(int(m.group()))
    # A timeline puts the year on a line of its own above the entry, which then uses the present tense.
    lines, cursor = [], s
    for _ in range(0 if years and _OPENS_WITH_YEAR.match(text) else 3):  # otherwise the entry above would date it
        line = document.source.line_before(cursor)
        if not line:
            break
        below = lines[-1] if lines else ""
        lines.append(line)
        cursor = max(0, document.source.text.rfind("\n", 0, cursor))
        if re.fullmatch(r"\W*(?:(?:im jahr|seit|in|ab)\s+)?(?:1[6-9]|20)\d\d\W*", line, re.IGNORECASE):
            if _FOUNDING_TILE.fullmatch(below):
                break  # "1984 / gegründet / über / 250 / Mitarbeiter": a tile of its own
            years.append(int(re.search(r"\d{4}", line).group()))
            from_heading = years[-1] == max(years) and _NOW.search(document.source.text[cursor: mention.start]) is not None
            break
    if years:
        year = max(years)
        if year > now_year:
            return ("time", f"the number refers to the future ({year})"), None
        if year < now_year - MAX_AGE_YEARS:
            # A year only on the line above is a heading of a timeline. If the sentence itself says "today", the page presents the number as current: a doubt, no proof.
            return ("time", f"it is a historical figure from {year}" + (", the year of the heading above it" if from_heading else "")), None
        return None, str(year)
    if _PAST_VERB.search(text) and not now:
        return ("time", "the sentence is in the past tense and gives no current date"), None
    return None, None


def borrowed_or_old(document: SourceDocument, start: int, num_end: int, end: int, company: CompanyContext) -> str | None:
    """Why a number of the page is a parent group's or a past headcount, or None. Only these two questions, for the
    website check of app/discovery; `check_headcount` asks all of them. `start` to `num_end` is the number."""
    doubt = parent_doubt(document, start, end, company)
    if doubt:
        return doubt.reason
    s, e = document.source.sentence(start, end)
    problem, _ = _time(document, s, e, Mention(0, start, num_end, end))
    return None if problem is None or "future" in problem[1] else problem[1]


def stated_scope(source: SourceText, mention: Mention) -> str:
    """The scope the wording gives one number of a page, in the vocabulary of ProposedClaim.scope."""
    s, e = source.sentence(mention.start, mention.end)
    if e - s > MAX_SENTENCE:
        return "company"
    found = mentions(source.flat[s:e])
    own = next((m for m in found if m.start == mention.start - s), None)
    clause = _clause(source.flat[s:e], own, [m for m in found if m is not own]) if own else source.flat[s:e]
    return next(word for word, scope in _CLAIMED.items() if scope == _scope(clause))


_COUNT_OF_A_SITE = re.compile(r"\b(?:Standorte?|Werk|Niederlassung|Büro|site|office|plant)\s+in\s+[A-ZÄÖÜ][^,.;]{1,60}?\b(?:mit|with)\s+(?:[a-zäöü.]+\s+){0,3}$")


def _is_rival(source: SourceText, mention: Mention, scope: str, places: list[str], company: CompanyContext) -> bool:
    """Another headcount of the same scope that is not said to be the company's either."""
    s, e = source.sentence(mention.start, mention.end)
    sentence = source.flat[s:e]
    if names_the_company(sentence, company) or _OUTSIDERS.search(source.flat[mention.num_end: mention.end]):
        return False  # "30 externe Fachkräfte" does not compete with the staff
    found = mentions(sentence)
    own = next((m for m in found if m.start == mention.start - s), None)
    if own and scope != "location" and _COUNT_OF_A_SITE.search(sentence[: own.start]):
        return False  # "ein weiterer Standort in Musterdorf mit rund 10 Mitarbeitenden"
    if own is None or _scope(clause := _clause(sentence, own, [m for m in found if m is not own])) != scope:
        return False
    return not (scope == "location" and places and _places(clause) and not any(same_town(a, b) for a in places for b in _places(clause)))


# "Es beschäftigt rund 600 Mitarbeiter" goes on about whatever the sentence in front is about, often a business that is
# bought or sold.
_DEAL = re.compile(r"\b(?:übern(?:ahme|immt|ommen|ehmen)|erw(?:irbt|orben|erb)|akquisition|verkauf\w*|joint venture|-Geschäft\b|acqui\w*|takeover|merger|divest\w*)", re.IGNORECASE)
_PRONOUN = re.compile(r"\W*(?:Es|Dieses|Diese|Dieser|Sie|It|This)\s+(?:\w+\s+){0,2}?(?:beschäftigt|zählt|hat|umfasst|employs|has)\b")


def _continues(document: SourceDocument, start: int, company: CompanyContext) -> bool:
    """The sentence directly in front speaks of the company, and no other organisation is named nearby."""
    text = document.source.flat[max(0, start - 400): start]
    if any(not is_own_mention(o[2], company) for o in organisations(text)) or _GROUP_CUE.search(text):
        return False
    front, at = [], start
    while len(front) < 2 and at > 1:
        at, end = document.source.sentence(at - 2, at - 2)
        front.insert(0, document.source.flat[at:end])
    return bool(front) and about_the_company(" ".join(front), company)


def check_headcount(
    document: SourceDocument, quote: tuple[int, int], value: int, claimed_scope: str, claimed_place: str | None,
    claimed_year: str | None, company: CompanyContext,
) -> HeadcountCheck:
    """Judge one occurrence of the quotation. `claimed_scope` uses the vocabulary of ProposedClaim.scope."""
    source = document.source
    flat = source.flat
    q_start, q_end = quote
    in_quote = [m for m in mentions(flat[q_start:q_end]) if m.value == value]
    boxed = not in_quote
    if boxed:
        in_quote = [m for m in labelled_above(source.text[q_start:q_end]) if m.value == value]
    if not in_quote:
        return HeadcountCheck(("value", f"the quotation does not state {value} employees"))
    if len(in_quote) > 1:
        return HeadcountCheck(("value", f"the quotation states {value} more than once"))
    local = in_quote[0]
    mention = Mention(value, local.start + q_start, local.num_end + q_start, local.end + q_start, local.people_only)
    if not 1 <= value <= 5_000_000:
        return HeadcountCheck(("value", "not a plausible number of employees"))

    s, e = source.sentence(mention.start, mention.end)
    sentence = flat[s:e]
    at = Mention(value, mention.start - s, mention.num_end - s, mention.end - s)
    others = [m for m in mentions(sentence) if m.start != at.start]
    clause = _clause(sentence, at, others)
    before = flat[max(s, mention.start - 80): mention.start]
    before = re.sub(r"(?:über|mehr als|rund|ca\.|circa|knapp|etwa|gut|more than|over|around|approximately|about|some)\s*$", "", before, flags=re.IGNORECASE)

    # --- meaning: a headcount of today's staff
    if mention.people_only and not _WORK.search(sentence):
        return HeadcountCheck(("meaning", "the sentence counts people, not employees"))
    if _LIMIT.search(before) or re.search(r"\d\s*(?:-|–|bis|to)\s*$", before):
        return HeadcountCheck(("meaning", "it is a limit, a range or a ratio, not a headcount"))
    if _CHANGE.search(before) or _NEW.search(flat[mention.num_end: mention.end]) or _HIRING.search(clause):
        return HeadcountCheck(("meaning", "it counts new or wanted employees, not the staff"))
    if _PLANNED.search(clause):
        return HeadcountCheck(("time", "it is a plan or a capacity, not the current headcount"))
    if _SERVED.search(before) or _SERVED_AFTER.search(flat[mention.end: e][:60]):
        return HeadcountCheck(("meaning", "it counts people the company serves, not its own employees"))
    if _SEASONAL.search(clause):
        return HeadcountCheck(("meaning", "it is a seasonal peak, not the regular staff"))
    if _PROPERTY.match(flat, mention.end) or _TRAINED.search(clause):
        return HeadcountCheck(("scope", "it counts people with one property, not the whole staff"))
    if _AT_OTHERS.search(clause):
        return HeadcountCheck(("entity", "the people work at another company"))
    if 0 < len(_PART.findall(clause)) < 3:  # production, sales and administration together are everybody
        return HeadcountCheck(("scope", "it counts one department or team, not the whole staff"))
    if _OUTSIDERS.search(flat[mention.num_end: mention.end]) or re.search(r"\behrenamtlich\w*|\bvolunteers?\b", clause, re.IGNORECASE):
        return HeadcountCheck(("meaning", "it counts volunteers, freelancers or external people, not the staff"))
    below = source.line_after(mention.end)
    if _NETWORK.search(clause) or "\n" in source.text[mention.start: mention.end] and _NETWORK.search(below):
        return HeadcountCheck(("entity", "it counts the people of a network, not of the company"))
    labelled = boxed or _LABELLED.search(flat[max(s, mention.start - 60): mention.end]) is not None
    if labelled and mention.end == mention.num_end and _OTHER_UNIT.match(source.text, mention.end):
        return HeadcountCheck(("meaning", "the number behind the label counts something else than employees"))
    if re.match(r"\s+(?:und|sowie|and|plus)\s+(?:ein|unser|a|our)\w*\s+(?:\w+\s+){0,4}?(?:team|helfer|assistent)", flat[mention.end:], re.IGNORECASE):
        return HeadcountCheck(("scope", "it counts one group of the staff; others are named beside it"))
    tile = _tile_problem(document, mention)
    if tile:
        return HeadcountCheck(tile)

    # --- entity
    reason = count_rejection(
        source.text[max(0, mention.start - 400): mention.start], flat[mention.start: mention.num_end],
        flat[mention.end: mention.end + 160], (company.name, company.legal_name))
    if reason and "historical" in reason and _NOW.search(before):
        reason = None  # "1990 waren wir zu dritt, heute 250 Mitarbeiter"; the date check below decides
    if reason:
        check = "time" if "historical" in reason else "meaning" if "year" in reason or "range" in reason else "entity"
        return HeadcountCheck((check, reason))
    owner = owner_problem(document, mention.start, mention.end, company)
    if owner:
        return HeadcountCheck(("entity", owner))
    if _PRONOUN.match(sentence) and _DEAL.search(f"{document.title} {flat[max(0, s - 700): s]}"):
        return HeadcountCheck(("entity", "the sentence goes on about a business that is bought or sold"))
    if not names_the_company(sentence, company):
        rivals = {
            m.value for m in mentions(flat)
            if m.value != value and m.value >= 10 and _is_rival(source, m, _scope(clause), _places(clause), company)
        }
        if rivals:
            shown = ", ".join(map(str, sorted(rivals)[:3]))
            return HeadcountCheck(("entity", f"the page also states {shown} employees without saying whose they are"))

    # --- time
    problem, year = _time(document, s, e, mention)
    if problem:
        return HeadcountCheck(problem)
    if claimed_year and (re.search(r"\d{4}", claimed_year) or [None])[0] != year:
        return HeadcountCheck(("time", f"the text does not date the number to {claimed_year}"))

    # --- meaning again, positively: nothing above speaks against the number, but the sentence has to speak for it
    listed = bool(others) and _ELLIPTIC.search(flat[max(s, mention.start - 30): mention.end]) is not None
    meant = antecedent(document, mention, company)
    if not (labelled or listed or states_headcount(sentence, at.start, at.end, company, continues=_continues(document, s, company), at_site=meant is not None)):
        return HeadcountCheck(("meaning", "the sentence does not state that these people are the company's staff"))

    # --- scope and location, from the wording only
    # "60 / Mitarbeiter / in Deutschland": the line below belongs to the number when the quotation shows it.
    where = ""
    if "\n" in source.text[mention.start: mention.end] and _WHERE_LINE.fullmatch(below.strip()) and flat.find(below, mention.end) + len(below) <= q_end:
        where = " " + below.strip()
        clause += where
    heading = source.line_before(mention.start) if source.text[:mention.start].rstrip(" >~").endswith("\n") else ""
    heading_towns = _places(heading) if _FIGURES_HEADING.search(heading) else []
    if len(heading_towns) == 1:  # "Daten und Fakten über Mustertec in Musterstadt"
        town = heading_towns[0]
        if claimed_scope != "site" or q_start > flat.rfind(town, 0, mention.start):
            return HeadcountCheck(("scope", f"the heading limits the number to {town}"))
        if claimed_place and not same_town(claimed_place, town):
            return HeadcountCheck(("location", f"the statement does not name {claimed_place}"))
        site = [x for x in company.sites if same_town(town, x.town)]
        return HeadcountCheck(None, "location", town, site[0] if len(site) == 1 else None, year)
    if meant:
        if claimed_scope != "site":
            return HeadcountCheck(("scope", f"it counts the staff in {meant.town}, not the whole company"))
        if claimed_place and not same_town(claimed_place, meant.town):
            return HeadcountCheck(("location", f"the statement does not name {claimed_place}"))
        if 0 <= meant.start < q_start and not _is_heading(meant.words):
            return HeadcountCheck(("location", f"the quotation leaves out the words that say which site is meant ({meant.town})"))
        if _SUBSET.search(clause):
            return HeadcountCheck(("scope", "it counts a part of the staff"))
        site = [x for x in company.sites if same_town(meant.town, x.town)]
        if company.sites and not site:
            return HeadcountCheck(("location", f"{meant.town} is no known site of this company"))
        return HeadcountCheck(None, "location", meant.town, site[0] if len(site) == 1 else None, year, meant.words if meant.start < 0 else None)
    if _ON_THE_SPOT.match(flat, mention.end):
        return HeadcountCheck(("location", "it counts the people at one site and does not say which"))
    scope = _scope(clause)
    tiled = tiles_around(source, mention).label_below  # then the line in front is the label of another number
    for neighbour in () if where else ("" if tiled else source.line_before(s), source.line_after(mention.end)):
        if 0 < len(neighbour) <= 60 and not mentions(neighbour) and not re.search(r"\d", neighbour) and _WIDE.search(neighbour):
            return HeadcountCheck(("scope", f"the adjacent line \"{neighbour}\" may widen the scope"))
    q_text = flat[max(s, q_start): min(e, q_end)]
    q_mentions = mentions(q_text)
    q_own = next((m for m in q_mentions if m.value == value), Mention(value, 0, len(q_text), len(q_text)))
    quoted_scope = _scope(_clause(q_text, q_own, [m for m in q_mentions if m is not q_own]) + where)
    if quoted_scope != scope:
        return HeadcountCheck(("scope", "the quotation leaves out the words that set the scope"))
    if _SUBSET.search(clause) and scope == "unspecified":
        return HeadcountCheck(("scope", "it counts a part of the staff that the text does not locate"))
    wanted = _CLAIMED.get(claimed_scope)
    if wanted != scope:
        return HeadcountCheck(("scope", f"claimed as {claimed_scope}, but the wording says {scope}"))
    places = _places(clause)
    local = _WORK_IN_TOWN.search(clause)
    if claimed_scope == "company" and local and _places(local.group()):
        return HeadcountCheck(("scope", f"it counts the staff in {_places(local.group())[0]}, not the whole company"))
    if claimed_scope == "company" and _SITE_SUBJECT.search(clause):
        return HeadcountCheck(("scope", "it counts the staff of one site, not the whole company"))
    if claimed_place and not any(same_town(claimed_place, p) for p in places):
        return HeadcountCheck(("location", f"the statement does not name {claimed_place}"))
    if scope != "location":
        return HeadcountCheck(None, scope, places[0] if len(places) == 1 else None, None, year)
    if len(places) > 1:
        return HeadcountCheck(("location", f"it names several places: {', '.join(places)}"))
    if places:
        site = [x for x in company.sites if same_town(places[0], x.town)]
        # The number is true for the named place, but it is attached to a known site only if that is the one meant.
        return HeadcountCheck(None, scope, places[0], site[0] if len(site) == 1 else None, year)
    if len(company.sites) != 1:
        return HeadcountCheck(("location", "it does not say which of the company's sites is meant"))
    site = company.sites[0]
    for m in _SITE_HEADING.finditer(flat[max(0, mention.start - 400): s]):
        town = m["town"] or m["town2"]
        if not same_town(town, site.town):
            return HeadcountCheck(("location", f"the preceding text is about a site in {town}"))
    return HeadcountCheck(None, scope, None, site, year)
