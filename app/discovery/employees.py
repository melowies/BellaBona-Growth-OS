"""Employee-count scope. These are five different facts and must never be mixed up:

  global       everyone, worldwide ("5,000 colleagues around the world")
  germany      everyone in Germany
  regional     a region, metropolitan area or federal state
  location     the people at ONE site (the only scope that can satisfy the on-site minimum)
  unspecified  a company-wide figure whose geography the source does not state

Estimated daily on-site attendance is a sixth concept (employees physically present per day). It is
not collected in Phase 3.5 and is always shown as "not estimated".

A smaller-scope count can never exceed a larger one (location <= regional <= Germany <= global), so any
published count below the minimum rules a site out, but only a LOCATION count at or above the minimum
can confirm it.
"""

from __future__ import annotations

import re

from app.discovery.normalize import tokens

SCOPES = ("global", "germany", "regional", "location", "unspecified")
SCOPE_LABELS = {
    "global": "Global (worldwide)",
    "germany": "Germany",
    "regional": "Regional",
    "location": "This location",
    "unspecified": "Company-wide (geography not stated)",
    "attendance": "Estimated daily on-site attendance",
}
FIELD_PREFIX = "employees"

_COUNTRIES = (
    "deutschland", "germany", "spanien", "spain", "china", "frankreich", "france", "usa", "oesterreich", "austria",
    "schweiz", "switzerland", "italien", "italy", "polen", "poland", "tschechien", "czech", "indien", "india",
    "grossbritannien", "uk", "england", "niederlande", "netherlands", "ungarn", "hungary", "rumaenien", "romania",
    "mexiko", "mexico", "brasilien", "brazil", "japan", "tuerkei", "turkey", "kanada", "canada", "schweden", "sweden",
)
_GLOBAL = re.compile(
    r"weltweit|worldwide|world-?wide|around the world|across the globe|global|international|in (?:ueber |über |mehr als |more than |over )?\d+ (?:laendern|ländern|countries|nations)|rund um den globus",
    re.IGNORECASE,
)
_GERMANY = re.compile(r"in deutschland|deutschlandweit|bundesweit|in germany|across germany|germany-wide", re.IGNORECASE)
_REGIONAL = re.compile(
    r"metropolregion|grossraum|großraum|region |in der region|nordbayern|mittelfranken|franken|bayernweit|in bayern|bavaria",
    re.IGNORECASE,
)
_LOCATION = re.compile(
    r"am standort|an diesem standort|an unserem standort|at this (?:site|location|office)|at our (?:\w+ )?(?:site|location|office|headquarters)|arbeiten hier|work here|dieser standort|this site",
    re.IGNORECASE,
)
# Wording that spreads the figure over several sites, or over people who work at customers' premises.
# "Vor Ort" alone says nothing about one site ("betreut durch 6 Büros vor Ort"), so it is not location evidence.
_NOT_ONE_SITE = re.compile(
    r"standorten\b|\bsites\b|\blocations\b"
    r"|\b(?:\d+|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf|mehrere[nr]?|viele[nr]?|alle[nr]?|unsere[nr]?|two|three|four|five|six|several|all|our)"
    r"\s+(?:\w+\s+)?(?:standorte|büros|niederlassungen|filialen|werken?|geschäftsstellen|häusern|offices|branches|plants)\b"
    r"|überwiegend|grösstenteils|mostly|mainly"
    r"|arbeitnehmerüberlassung|zeitarbeit|leiharbeit|temporary staff|temp(?:orary)? workers",
    re.IGNORECASE,
)
_NAMED_SITE = re.compile(r"\b[Ss]tandort(?:\s+in)?\s+([A-ZÄÖÜ][\wäöüß\-]+)")


def named_site(snippet: str | None) -> str | None:
    """The place a statement names ("am Standort Barsbüttel"), or None."""
    match = _NAMED_SITE.search(snippet or "")
    return match.group(1) if match else None


def classify_scope(snippet: str | None) -> str:
    """Scope of an employee statement, judged only from the quoted text. Unclear means unspecified."""
    text = (snippet or "").replace("ß", "ss")
    if not text.strip():
        return "unspecified"
    lowered = text.lower()
    countries = {c for c in _COUNTRIES if re.search(rf"\b{c}\b", lowered)}
    if _GLOBAL.search(text) or len(countries) >= 2:
        return "global"
    if _LOCATION.search(text) and not _NOT_ONE_SITE.search(text):
        return "location"
    if _GERMANY.search(text) or countries == {"deutschland"} or countries == {"germany"}:
        return "germany"
    if _REGIONAL.search(text):
        return "regional"
    return "unspecified"


# ------------------------------------------------------------------ whose headcount is it?
# A number next to "Mitarbeiter" is only the company's headcount when the sentence is about the company.
_NAME_WORD = r"[A-ZÄÖÜ][\w&'’\-]*"
_ORGANISATION = (
    rf"(?P<org>(?:{_NAME_WORD}[ ]+){{1,4}}?)(?:Group|Gruppe|Konzerns?|Holding|AG|SE|N\.V\.|Inc\.?|plc|S\.A\.|GmbH)(?![\w\-])"
    r"|(?P<org2>[A-ZÄÖÜ][\w&]*)-(?:Gruppe|Group|Konzerns?)(?!\w)"
)
_ORG_BEFORE = re.compile(_ORGANISATION)
_ORG_AFTER = re.compile(rf"\s*(?:of|at|in|bei|der|des)\s+(?:the\s+|der\s+|des\s+)?(?:{_ORGANISATION})")
_GENERIC_NAME = {
    "die", "der", "das", "the", "und", "and", "gruppe", "group", "holding", "konzern", "deutschland", "germany",
    "international", "unternehmen", "unternehmensgruppe", "firmengruppe", "gmbh", "ag", "se", "co", "kg", "mbh", "com", "de", "www",
}
_OWN_VOICE = re.compile(r"\b(?:wir|unser\w*|we|our)\b", re.IGNORECASE)
_LABEL_AFTER = re.compile(r"\s*:\s*(?:über|ca|rund|etwa|>|\d)", re.IGNORECASE)
_YEAR_CUE = re.compile(
    r"(?:gründ\w*|geschäftsjahr|established|founded|since|seit|jahr|\d{1,2}\.\d{1,2}\.)\s*:?\s*$", re.IGNORECASE)
_BRACKET = re.compile(
    r"(?:\bbis(?: zu)?|\bunter|weniger als|fewer than|less than|up to|<)\s*$|(?<![\d.])(?P<low>\d{1,3})\s*[–-]\s*$", re.IGNORECASE)
_SEGMENT = re.compile(
    r"\b(?:für|for)\s+(?:\w+\s+){0,2}?(?:unternehmen|betriebe|firmen|organisationen|einrichtungen|companies|businesses)\s+(?:mit|ab|with)\s*$"
    r"|\bsie ein unternehmen,? das\s*$", re.IGNORECASE)
_CUSTOMER_CUE = re.compile(
    r"vertrauen (?:auf )?uns|trusted by|trust us|kundenstimmen|testimonials?|das sagen unsere kunden|unsere kunden sagen"
    r"|kunden von \w+ sind|seit(?:dem)? wir [^.]{0,80}(?:eingeführt|nutzen|einsetzen)|unseren mandaten", re.IGNORECASE)
_USERS_AFTER = re.compile(r"\s*,?\s*(?:die|welche|who)\s+(?:täglich\s+)?(?:darauf|damit)\b", re.IGNORECASE)
_CUSTOMER_STORY = re.compile(
    rf"(?P<org>{_NAME_WORD}(?:\s+(?:&|{_NAME_WORD}))*),\s+(?:an?|eine?[mnr]?)\s+[^,.;]{{0,40}}(?:business|company|unternehmen|betrieb)\s+(?:with|mit)\s*$")
_PROJECT = re.compile(r"\b(?:rollout|inbetriebnahme|migration)\s+(?:mit|für)\s*$", re.IGNORECASE)
_SUBSIDIARY = re.compile(r"\btochter(?:gesellschaft|firma|unternehmen)\s+mit\b[^.]{0,50}$", re.IGNORECASE)
_PARTNERS_AFTER = re.compile(r"\s*(?:in|bei)\s+(?:\w+\s+)?\d*\s*partner(?:firmen|unternehmen|betrieben)\b", re.IGNORECASE)
_PAST = re.compile(
    r"\b(?:1[89]\d\d|200\d|201[0-5])\b[^.]{0,60}\b(?:hatte|zählten?|beschäftigten?|arbeiteten|waren)\b[^.]{0,30}$", re.IGNORECASE)
_THEN = re.compile(r"\b(?:damals|seinerzeit)\b", re.IGNORECASE)


IS_HISTORICAL = "it is a historical figure"  # app/research adds the year
IS_PAST_TENSE = "the sentence is in the past tense"
IS_A_YEAR = "the number is a year, not a headcount"
IS_ANOTHER_LABEL = "the number belongs to the preceding label, not to the headcount"
NO_HEADCOUNT = {IS_A_YEAR, IS_ANOTHER_LABEL}  # every other reason means: a headcount, but somebody else's


def is_somebody_elses(reason: str) -> bool:
    """Whether a rejected headcount belongs to another organisation. A year or an old figure of the company does not."""
    return reason not in NO_HEADCOUNT and not reason.startswith((IS_HISTORICAL, IS_PAST_TENSE))


def _is_own_name(org: str, own_names: tuple[str | None, ...]) -> bool:
    """True when the named organisation is the company itself, or when the text names nobody in particular."""
    words = [w for w in tokens(org) if w not in _GENERIC_NAME]
    if not words:
        return True
    for name in own_names:
        own = [w for w in tokens(name) if w not in _GENERIC_NAME]
        joined = "".join(own)
        if any(w in own or (len(w) >= 4 and w in joined) for w in words):
            return True
        if len(own) >= 2 and "".join(words) == "".join(w[0] for w in own):
            return True  # an abbreviation of the company's own name
    return False


def count_rejection(before: str, number: str, after: str, own_names: tuple[str | None, ...] = ()) -> str | None:
    """Why a published number is NOT this company's current headcount, or None when nothing speaks against it.

    `before` and `after` are the text around "<number> Mitarbeiter"; `own_names` are the company's name, legal
    name and domain. Only wording that contradicts ownership rejects a count.
    """
    blocks = "\n".join(" ".join(line.split()) for line in before.replace("\xad", "").split("\n"))
    before, after = (" ".join(t.replace("\xad", "").split()) for t in (before, after))
    digits = number.strip()
    if digits.isdigit() and 1800 <= int(digits) <= 2035 and _YEAR_CUE.search(before[-30:]):
        return IS_A_YEAR
    if _LABEL_AFTER.match(after):
        return IS_ANOTHER_LABEL
    bracket = _BRACKET.search(before[-30:])
    if bracket or _SEGMENT.search(before[-90:]):
        return "it describes a company size range or target group, not this company"
    if _PROJECT.search(before[-40:]):
        return "it describes a customer project, not this company"
    cue = None
    for cue in _CUSTOMER_CUE.finditer(before[-260:]):
        pass
    if _USERS_AFTER.match(after) or (cue and not _OWN_VOICE.search(before[-260:][cue.end():])):
        return "it comes from a customer reference or testimonial"
    story = _CUSTOMER_STORY.search(before[-120:])
    if story and not _is_own_name(story["org"], own_names):
        return f"it describes a customer, {story['org'].strip()}"
    if _SUBSIDIARY.search(before[-90:]) or _PARTNERS_AFTER.match(after):
        return "it describes a subsidiary or partner companies"
    if _PAST.search(before[-120:]) or _THEN.search(after[:40]) or _THEN.search(before[-40:]):
        return IS_HISTORICAL
    owner = _ORG_AFTER.match(after)
    if owner is None:
        # Named shortly before the number and connected to it by words, not in an unrelated page block. A name
        # cut off by the start of an excerpt is not judged.
        window = blocks[-120:]
        named = [m for m in _ORG_BEFORE.finditer(window) if m.start() > 0 and set(tokens(m["org"] or m["org2"])) - _GENERIC_NAME]
        between = window[named[-1].end():] if named else ""
        if len(between) <= 75 and between.count("\n") <= 1 and re.search(r"[A-Za-z]{3}", between) and not _OWN_VOICE.search(between):
            owner = named[-1]
    if owner is not None:
        org = (owner["org"] or owner["org2"] or "").strip()
        if own_names and not _is_own_name(org, own_names):
            return f"it describes another organisation or parent group, {org}"
    return None


def rejected_excerpt(excerpt: str, reason: str) -> str:
    """Stored text of a headcount that is kept as evidence but not used."""
    return f"{excerpt} [Not used: {reason}]"


CHECK_FIELD = "check_employees"
# The reasons that doubt whose headcount it is, and prove nothing: the text before or beside the number names the operator
# of the website, a group, or another organisation, but does not say the number is theirs. Everything else a rule finds
# (a client, an old figure, another organisation named as the subject, a year, a limit) is evidence that it is not the staff.
_ONLY_A_DOUBT = re.compile(
    r"which is not clearly this company|so the owner is ambiguous|^the preceding text is about another organisation"
    r"|^it is about a group, parent, subsidiary or partner|, the year of the heading above it$")


def is_only_a_doubt(reason: str | None) -> bool:
    """Whether a rejected headcount is rejected for lack of proof of its owner, not for proof that it is not the staff's."""
    return bool(reason) and _ONLY_A_DOUBT.search(reason) is not None


def checked_excerpt(excerpt: str, reason: str) -> str:
    """Stored text of a headcount that is not used until a person has looked at it."""
    return f"{excerpt} [Check needed: {reason}]"


def field_name(scope: str) -> str:
    return f"{FIELD_PREFIX}:{scope if scope in SCOPES else 'unspecified'}"


def is_employee_field(name: str | None) -> bool:
    return bool(name) and (name == FIELD_PREFIX or name.startswith(FIELD_PREFIX + ":"))


def scope_of_field(name: str | None) -> str:
    """Scope encoded in an evidence field name. The legacy plain "employees" counts as unspecified."""
    if name and ":" in name:
        scope = name.split(":", 1)[1]
        return scope if scope in SCOPES else "unspecified"
    return "unspecified"


def normalise_scope(scope: str | None) -> str:
    if scope in (None, "", "company"):
        return "unspecified"
    return scope if scope in SCOPES else "unspecified"
