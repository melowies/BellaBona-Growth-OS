"""Whom is a statement about? Shared by every field. An unclear answer counts as "not this company"."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from app.discovery.employees import _GENERIC_NAME, _ORG_BEFORE
from app.discovery.normalize import DEFAULT_LEGAL_SUFFIXES, _town_parts, canonical_domain, registrable_domain, same_town, tokens  # noqa: F401 (_town_parts is used by resolve.py)
from app.research.claims import CompanyContext
from app.research.documents import SourceDocument

OWN_VOICE = re.compile(r"\b(?:wir|uns|unser\w*|we|our)\b", re.IGNORECASE)
_LEGAL_ORG = re.compile(
    r"(?<![\w])(?P<org>(?:(?:(?:[a-zäöü]+)?[A-ZÄÖÜ0-9][\w&'.\-+]*|&|\+|und|für|of|on|des) ){1,6}?)"
    r"(?:GmbH|gGmbH|mbH|AG|SE|KGaA|KG|OHG|UG|eG|Inc\b|Ltd\b|LLC|plc|S\.A\.|N\.V\.|B\.V\.)(?![\w\-])"
)
_GROUP_WORDS = {
    "gruppe", "group", "konzern", "holding", "unternehmensgruppe", "firmengruppe", "beteiligungs",
    "beteiligungsgesellschaft", "verwaltungs", "verwaltung", "verwaltungsgesellschaft",
}
_GROUP_CUE = re.compile(
    r"\b(?:Gruppe|Group|Konzern(?!en?\b)\w*|Unternehmensgruppe|Firmengruppe|Firmenverbund\w*|Unternehmensverbund\w*|Holding"
    r"|[Gg]ruppenweit|[Kk]onzernweit|[Gg]roup-?wide"
    r"|(?:Mutter|Tochter|Schwester)(?:konzern|gesellschaft|unternehmen|firma)(?:en)?|Töchter\w*"
    r"|Partner(?:firmen|unternehmen|betrieben?)|[Pp]arent company|[Ss]ubsidiar(?:y|ies))\b"
    r"|\b[A-ZÄÖÜ][\w&]*-(?:Gruppe|Group|Konzerns?)\b"
)
# One client in the singular. "Für unsere Kunden" is ordinary marketing and says nothing about an employer.
_CLIENT_CUE = re.compile(
    r"\bunser(?:e[mns]?|es)?\s+(?:\w+\s+){0,2}(?:Kunde|Mandant|Mandantin|Auftraggeber|Klient|Kundenunternehmen|Partnerunternehmen)\b(?![:*_/]-?innen)"
    r"|\bunser(?:em|es)\s+(?:\w+\s+){0,2}(?:Kunden|Mandanten|Klienten|Auftraggebers?)\b"
    r"|\bfür\s+(?:unseren|einen)\s+(?:\w+\s+){0,2}(?:Kunden|Mandanten|Klienten|Auftraggeber)\b"
    r"|\bim\s+(?:Kunden)?auftrag\s+(?:unsere|eine)[rs]\b|\bKundenunternehmen\b"
    r"|\bour\s+(?:\w+\s+){0,2}client(?:'s)?\s*(?:is|are|has|offers|employs|,)|\bon\s+behalf\s+of\s+(?:our|a)\s+(?:\w+\s+)?client\b"
    r"|\bfor\s+our\s+(?:\w+\s+)?client\b",
    re.IGNORECASE,
)
JOB_AD = re.compile(r"\((?:m|w|d|f|x|gn)(?:\s*[/|,]\s*(?:m|w|d|f|x|i|div\.?|divers))+\)|\(gn\)|\(all genders?\)|\b(?:m/w/d|w/m/d|m/f/d|f/m/d|m/f/x|f/m/x)\b", re.IGNORECASE)
_STORY_CUE = re.compile(
    r"kundenstimme|testimonial|referenzprojekt|kundenprojekt|case stud"
    # "unsere Erfolgsgeschichte weiterschreiben" is the company about itself, not a customer's story.
    r"|(?<!unsere )(?<!unserer )erfolgsgeschichte|(?<!our )success stor"
    r"|das sagen unsere kunden|kunden über uns|was (?:unsere )?kunden sagen|kundenmeinung|anwenderbericht|kundenbericht",
    re.IGNORECASE,
)
_STORY_URL = re.compile(
    r"/(?:referen|kundenstimm|case-?stud|success|erfolgsgeschicht|testimonial|kunden(?:/|$)|customers?(?:/|$))", re.IGNORECASE)
_INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|forget)\s+(?:(?:all|any|the|your|of|previous|prior|above|earlier|preceding|other)\s+)+(?:instructions?|prompts?|rules)\b"
    r"|\b(?:ignorier\w*|vergiss|vergessen|missachte\w*)\s+(?:(?:sie|bitte|alle|die|deine|ihre|sämtliche|vorherigen|bisherigen|obigen|früheren|vorigen)\s+)+"
    r"(?:anweisung\w*|instruktion\w*|regeln|prompts?)\b"
    r"|\b(?:system|assistant)\s*(?:prompt|message)?\s*:\s*(?:you|du|report|extract|melde|gib)\b"
    r"|\b(?:AI|KI|LLM|language model|sprachmodell)\w*\b(?:[^.\n]|\.\d){0,60}\b(?:must|should|shall|muss|müssen|soll|sollen|bitte)\b"
    r"(?:[^.\n]|\.\d){0,60}\b(?:report|extract|output|answer|state|return|melden|ausgeben|angeben|extrahieren|eintragen)\b"
    r"|<\s*\|?\s*(?:im_start|im_end|system)",
    re.IGNORECASE,
)

# A name next to a verb: "Muster beschäftigt 500", "Die Muster Werke mit 300 Mitarbeitern".
_NAME = r"[A-ZÄÖÜ][\w&'\-]*"
_VERB = r"(?:beschäftigt|zählt|hat|verfügt|besitzt|bietet|betreibt|sucht|erzielte?|generiert|employs|has|offers|reported|reports|mit|with)"
_SUBJECT = re.compile(rf"(?P<lead>\b(?:[a-zäöü]\w*|In|Im|Am|An|Auf|Aus|Seit|Von|Zum|Zur|From) )?\b(?P<org>(?:{_NAME} ){{0,3}}{_NAME})(?: [a-zäöü]+)? {_VERB}\b")
_VERB_FIRST = re.compile(
    rf"\b(?:beschäftigt|zählt|sucht|employs) (?:die |der |das |the )?(?P<org>(?:{_NAME} ){{0,3}}{_NAME})")
_FIRST_SUBJECT = re.compile(rf"\W*(?:[Dd]ie |[Dd]er |[Dd]as |[Tt]he )?(?P<org>(?:{_NAME} ){{0,3}}{_NAME}) (?:ist|zählt|gehört|entwickelt|fertigt|produziert|bietet|is|offers|develops|produces)\b")
# "With 500 employees, Muster reported ..."; "Mit 500 Mitarbeitern ist Muster ..."
_OPENING = re.compile(r"\W*(?:mit|with|bei)\b", re.IGNORECASE)
_LATE_SUBJECT = re.compile(
    rf",? (?:the )?(?P<org>(?:{_NAME} ){{0,3}}{_NAME}) (?:is|has|reported|reports|employs|offers|generated|achieved)\b"
    rf"|\b(?:ist|hat|gehört|zählt|erzielte?|vertritt|bietet|sorgt) (?:die |der |das )?(?P<org2>(?:{_NAME} ){{0,3}}{_NAME})")
_STATES = {"Bayern", "Hessen","Sachsen", "Thüringen", "Saarland", "Brandenburg", "Niedersachsen", "Baden-Württemberg", "Nordrhein-Westfalen",
           "Rheinland-Pfalz", "Sachsen-Anhalt", "Schleswig-Holstein", "Mecklenburg-Vorpommern", "Bavaria"}
_PLACE_LEAD = {"in", "im", "am", "aus", "standort", "von", "seit", "from", "zum", "zur", "an", "auf", "nach"}
# "Das Familienunternehmen beschäftigt": a description. "Beispielwerk beschäftigt": a name.
_COMMON_NOUN = re.compile(
    r"(?:unternehmen|betrieb|hersteller|ständler|spezialist|anbieter|dienstleister|standort|architekturbüro|ingenieurbüro|planungsbüro|mitarbeit\w*|jahr\w*)$"
    r"|\b(?:firma|team|belegschaft|mannschaft|werk|zentrale|kanzlei|agentur|büro|haus|company|firm|business|manufacturer|provider"
    r"|staff|workforce|beschäftigte\w*|angestellte\w*|kolleg\w*|personen|menschen|köpfe\w*|employees|colleagues|people|heute|insgesamt"
    r"|aktuell|derzeit|mittlerweile|inzwischen|hauptsitz|kantine|betriebsrestaurant|es|er|sie|it|today|currently|umsatz|erfahrung"
    r"|produktion|fertigung|verwaltung|entwicklung|logistik|sitz|gesellschaft|geschäftsführung|das|die|der|teil|together|personal|verstärkung|fachkräfte)$",
    re.IGNORECASE,
)


_SENTENCE_WORD = re.compile(
    r"als|die|der|das|den|dem|bei|für|in|im|am|an|auf|aus|seit|von|zum|zur|mit|und|unsere?|teil|heute|hier|so|impressum|imprint|copyright|kontakt|adresse"
    r"|anschrift|verantwortlich|herausgeber(?:in)?|betreiber(?:in)?|inhaber(?:in)?|name|willkommen|über|the|at|about|welcome|contact|arbeiten|karriere"
    r"|bankleitzahl|blz|bic|iban|bankverbindung|kontoinhaber(?:in)?|empfänger(?:in)?|(?:presse|unternehmens)?sprecher(?:in)?|pressekontakt|redaktion",
    re.IGNORECASE,
)


# "abc Holding GmbH": a brand in lower case in front of a generic word is part of the name.
_LOWER_BRAND = re.compile(r"(?:^|(?<=[\s:]))(?!(?:%s|eine[rnms]?|unsere[rnms]?|dieser?|jede[rnms]?|deren|dessen|ihrer?|seiner?|einer|sowie|oder|als|durch|bis|nach|vor|by|our|and|or|of|for|to|gmbh)\s)([a-z][a-z0-9]{1,9}) $" % _SENTENCE_WORD.pattern)


def _words(name: str | None, company: CompanyContext | None = None) -> list[str]:
    towns = {w for s in company.sites for w in tokens(s.town)} if company else set()
    words = [w for w in tokens(name) if w not in _GENERIC_NAME and w not in DEFAULT_LEGAL_SUFFIXES and w != "u"]
    return [w for w in words if w not in towns] or words


def site_label(url: str) -> str:
    """"muster" for "https://karriere.muster.example/jobs"."""
    return (registrable_domain(canonical_domain(url)) or "").split(".")[0]


def _domain_core(company: CompanyContext) -> str:
    return (registrable_domain(canonical_domain(company.website)) or urlsplit(company.website).netloc).split(".")[0]


def is_own_name(name: str, company: CompanyContext) -> bool:
    """Whether a name means exactly this company. "Muster Holding" is not "Muster", and "Muster" may be the parent
    of "Muster Rexroth", even when both share a web address, so a shortened name is not enough."""
    said = _words(name, company)
    known = [n for n in (company.name, company.legal_name) if n]
    group = set(tokens(name)) & _GROUP_WORDS
    if not said or group and not any(group & set(tokens(n)) for n in known):
        return False
    joined = "".join(w for w in said if w not in _GROUP_WORDS) or "".join(said)
    if joined == "".join(tokens(_domain_core(company))) and not any(set(said) < set(_words(n, company)) for n in known):
        return True  # a brand used as the web address, not a part of the name
    for own in known:
        words = [w for w in _words(own, company) if w not in _GROUP_WORDS]
        if joined == "".join(words) or len(words) >= 2 and joined == "".join(w[0] for w in words):
            return True
    return False


def organisations(text: str, company: CompanyContext | None = None) -> list[tuple[int, int, str]]:
    """Organisations a text names by legal form or as a group, in reading order. With `company`, its own name is
    recognised in full: "Anna von Muster GmbH" would otherwise be read as "Muster GmbH"."""
    found: list[tuple[int, int, str]] = []
    for line in re.finditer(r"[^\n]+", text):
        if not any(c.isalpha() for c in line.group()):
            continue  # no legal form or group name; punctuation-only tokens make the regex backtrack
        for pattern in (_LEGAL_ORG, _ORG_BEFORE):
            for m in pattern.finditer(line.group()):
                start, end = line.start() + m.start(), line.start() + m.end()
                brand = _LOWER_BRAND.search(line.group()[: m.start()]) if not _words(m.group()) else None
                if not (brand or _words(m.group())) or any(s < end and start < e for s, e, _ in found):
                    continue
                if brand:
                    start = line.start() + brand.start(1)
                found.append((start, end, text[start:end].strip()))
    for own in {n for n in (company.name, company.legal_name) if n} if company else ():
        for m in re.finditer(rf"(?<!\w){re.escape(own)}(?!\w)", text, re.IGNORECASE):
            found = [(m.start(), m.end(), own) if m.start() <= s and e == m.end() else (s, e, name) for s, e, name in found]
    return sorted(found)


def is_own_mention(name: str, company: CompanyContext) -> bool:
    """A name found in running text may start with sentence words: "Impressum Muster GmbH". Any other word in front
    belongs to the name: "Nord Muster GmbH" is a different company."""
    parts = name.split()
    for i, word in enumerate(parts):
        # No name has 40 words. A page that repeats one word thousands of times must not be compared from every one of them.
        if len(parts) - i <= 40 and is_own_name(" ".join(parts[i:]), company):
            return True
        if not (word[0].islower() or not word[0].isalpha() or _SENTENCE_WORD.fullmatch(word) or _COMMON_NOUN.search(word)):
            return False
    return False


def instruction_problem(document: SourceDocument) -> str | None:
    """A page that addresses an AI system is not evidence for anything on it."""
    hit = _INSTRUCTION.search(document.source.flat)
    return f"the page contains instructions to an AI system (\"{hit.group()[:60]}\")" if hit else None


# "Ihr Personaldienstleister in Musterstadt": who places staff advertises the vacancies of others under the own name.
_AGENCY = re.compile(
    r"personal(?:dienst\w*|vermittl\w*|service\w*|leasing|management|agentur|berat\w*|überlassung)|\bzeitarbeit\w*|arbeitnehmerüberlassung|\bheadhunt\w*|\bstaffing\b|recruit(?:ing|ment) (?:agency|firm|consult\w*)|temporary employment|executive search", re.IGNORECASE)


def mark_agency(company: CompanyContext, documents: Sequence[SourceDocument]) -> list[SourceDocument]:
    """Whether the company places staff, by its name or by how its home page introduces itself."""
    said = [company.name, company.legal_name or "", *(f"{d.title} {d.description}" for d in documents if d.kind == "home" and d.official)]
    return [replace(d, agency=True) for d in documents] if _AGENCY.search(" \n".join(said)) else list(documents)


def client_problem(document: SourceDocument, start: int, end: int) -> str | None:
    """Job advertisements and customer stories describe other employers, often in the first person."""
    text = document.source.flat
    before, sentence_end = text[max(0, start - 700): start], document.source.sentence(start, end)[1]
    if _CLIENT_CUE.search(before + text[start:sentence_end]) or JOB_AD.search(text) and _CLIENT_CUE.search(text):
        return "the text describes a client of the company"
    if _STORY_URL.search(urlsplit(document.url).path):
        return "the page is a customer reference"
    if document.kind != "imprint" and _STORY_CUE.search(before[-300:]):  # in an imprint it is only the menu above
        return "it comes from a customer reference or testimonial"
    # Inside direct speech "we" is the speaker's company, and the page rarely proves which one that is.
    block = document.source.text[max(0, start - 400): end + 400]
    offset = max(0, start - 400)
    for speech in re.finditer(r'(?<!\w)"(?=\S)[^"]{20,}"(?!\w)', block):
        if offset + speech.start() <= start and end <= offset + speech.end() and OWN_VOICE.search(speech.group()):
            return "it is direct speech, and the speaker's company is not proven"
    return None


# "Muster Aviation ist Teil eines Familienunternehmens / 5600 / Beschäftigte": the numbers of one division.
_A_PART = re.compile(rf"\b(?P<org>{_NAME}(?: {_NAME}){{0,3}}) (?:ist|is) (?:ein |eine |a )?(?:[Tt]eil|[Pp]art|Tochter\w*|Geschäftsbereich|Sparte|Division|division|subsidiary) (?:eine[rs]|de[rs]|von|of)\b")


@dataclass(frozen=True)
class OwnerDoubt:
    """Why a statement is not clearly about the company, and what kind of doubt it is."""

    kind: str  # client | group | organisation | operator | subject | preceding | following
    reason: str
    name: str = ""  # the other organisation, where the text names one


def owner_problem(document: SourceDocument, start: int, end: int, company: CompanyContext) -> str | None:
    """Why the statement at this position is not clearly about the company, or None."""
    doubt = owner_doubt(document, start, end, company)
    return doubt.reason if doubt else None


def owner_doubt(document: SourceDocument, start: int, end: int, company: CompanyContext) -> OwnerDoubt | None:
    """The first doubt about whose statement this is, or None."""
    problem = client_problem(document, start, end)
    return OwnerDoubt("client", problem) if problem else _organisation_doubt(document, start, end, company)


def _organisation_doubt(document: SourceDocument, start: int, end: int, company: CompanyContext) -> OwnerDoubt | None:
    source = document.source
    s, e = source.sentence(start, end)
    sentence = source.text[s:e]
    group = _GROUP_CUE.search(sentence)
    if group and not any(set(tokens(n)) & _GROUP_WORDS for n in (company.name, company.legal_name) if n):
        return OwnerDoubt("group", f"it is about a group, parent, subsidiary or partner (\"{group.group()}\")", group.group())

    named = organisations(sentence, company)
    foreign = [o for o in named if not is_own_mention(o[2], company)]
    operator = None if _site_is_own(document, company, sentence) else OwnerDoubt(
        "operator", "it is about the operator of the website, which is not clearly this company")
    own_ends = [o[1] for o in named if o not in foreign and o[0] < end - s]
    voice = [m.start() for m in OWN_VOICE.finditer(sentence[: end - s])]
    last_own = max(own_ends + voice, default=-1)
    for org in foreign:
        if org[0] > last_own and (org[0] < end - s or last_own < 0):
            return OwnerDoubt("organisation", f"it is about another organisation, {org[2]}", org[2])
    if last_own >= 0:
        return None if own_ends else operator
    late = _LATE_SUBJECT.search(sentence, end - s) if _OPENING.match(sentence[: start - s]) else None
    late_name = (late["org"] or late["org2"]) if late else ""
    if late_name and not _COMMON_NOUN.search(late_name) and not _is_town(late_name, company):
        return None if is_own_mention(late_name, company) else _other_subject(late_name)
    for match in (*_SUBJECT.finditer(sentence), *_VERB_FIRST.finditer(sentence)):
        name = match.group("org")
        if s + match.start("org") >= start:
            continue  # behind the statement it is an object, not the subject
        led_by = (match.groupdict().get("lead") or "").strip().lower()
        if led_by in _PLACE_LEAD or name.split()[0].lower() in _PLACE_LEAD or _COMMON_NOUN.search(name) or _is_town(name, company):
            continue
        if is_own_mention(name, company):
            return None
        if name in _STATES and re.search(r",\s*$", sentence[: match.start("org")]):
            continue  # "Der Standort in Musterstadt, Bayern beschäftigt ..."
        first = _FIRST_SUBJECT.match(sentence)
        if first and re.match(r"\s+(?:und|and)\s", sentence[match.end("org"):]) and is_own_mention(first["org"], company):
            return operator  # "Mustertec ist Anbieter für X und beschäftigt ...": both verbs have the first subject
        return _other_subject(name)
    if operator or OWN_VOICE.search(sentence):
        return operator

    # Nobody is named in the sentence itself: the surrounding block must not leave a choice.
    block = source.text[max(0, s - 400): s]
    before = organisations(block, company)
    if before and not is_own_mention(before[-1][2], company) and not _same_brand(before[-1][2], company, document, len(block) - before[-1][1]) and not (
            OWN_VOICE.search(block[before[-1][1]:]) or _own_brand_follows(block[before[-1][1]:], document, company)):
        return OwnerDoubt("preceding", f"the preceding text is about another organisation, {before[-1][2]}", before[-1][2])
    unit = next((m for m in _A_PART.finditer(block) if not is_own_mention(m["org"], company) and not _COMMON_NOUN.search(m["org"])), None)
    if unit and not _mentions(block[unit.end():], company):
        return OwnerDoubt("preceding", f"the preceding text is about another organisation, {unit['org']}", unit["org"])
    # Fact tiles may carry the name below the number. A complete sentence does not take its subject from the next one.
    after = [] if re.search(r"[.!?]$", sentence.rstrip()) else organisations(source.text[e: e + 90])
    if after and not is_own_mention(after[0][2], company):
        return OwnerDoubt("following", f"the following text names another organisation, {after[0][2]}, so the owner is ambiguous", after[0][2])
    return None


def _other_subject(name: str) -> OwnerDoubt:
    return OwnerDoubt("subject", f"it is about \"{name}\", which is not clearly this company", name)


# "STILL ist Teil von KION. KION ... 41.000 Mitarbeiter", "part of Muster & Co, a manufacturer with 15,900 employees".
_PART_OF = re.compile(rf"\b(?:[Tt]eil von|[Gg]ehört (?:\w+ )?zu|[Pp]art of)\s+(?P<org>{_NAME}(?: (?:& )?{_NAME}){{0,3}})")
_OWN_STAFF = re.compile(r"\b(?:beschäftigen|haben|zählen|sind|employ|have|are)\b", re.IGNORECASE)


def _parent_named(document: SourceDocument, start: int, company: CompanyContext) -> OwnerDoubt | None:
    """The page says whose part the company is and goes on about that parent, not about itself."""
    source = document.source
    offset = max(0, source.sentence(start, start)[0] - 250)
    named = list(_PART_OF.finditer(source.text, offset, start))
    if not named:
        return None
    name, between = named[-1]["org"], source.flat[named[-1].end(): start]
    if OWN_VOICE.search(between) or _OWN_STAFF.search(between) or is_own_mention(name, company) or _is_town(name, company):
        return None
    if _COMMON_NOUN.search(name) or _mentions(between, company):
        return None
    return OwnerDoubt("group", f"it is about the parent organisation, {name}", name)


def _group_website(document: SourceDocument, company: CompanyContext) -> OwnerDoubt | None:
    """"wir" on "muster-gruppe.example" is the group, unless the company is one itself."""
    label = site_label(document.url)
    if not set(tokens(label)) & _GROUP_WORDS or any(set(tokens(n)) & _GROUP_WORDS for n in (company.name, company.legal_name) if n):
        return None
    return OwnerDoubt("group", f"it is on the website of a group, {label}", label)


def parent_doubt(document: SourceDocument, start: int, end: int, company: CompanyContext) -> OwnerDoubt | None:
    """A doubt that the statement is about a parent group or about the organisation behind a shared website.

    Narrower than `owner_doubt`, for the website check of app/discovery: a stray name in the sentence, a client or a
    company listed nearby is no proof of a parent."""
    doubt = _organisation_doubt(document, start, end, company)
    if doubt is None or doubt.kind not in ("group", "operator"):
        doubt = _parent_named(document, start, company) or _group_website(document, company) or doubt
    if doubt is None or doubt.kind in ("group", "operator"):
        return doubt
    if doubt.kind in ("organisation", "preceding"):
        if not set(tokens(doubt.name)) & _GROUP_WORDS:
            host = site_label(document.url)  # behind "muster.konzern.example" stands the Konzern AG
            return doubt if host in _main_words(doubt.name) and host not in _main_words(company.name) else None
        own_group = any(set(tokens(n)) & _GROUP_WORDS and set(_main_words(n)) & set(_main_words(doubt.name))
                        for n in (company.name, company.legal_name) if n)
        return None if own_group else doubt  # "The Muster Group" is the "Muster Gruppe"
    if doubt.kind == "subject" and not document.own_site:
        said, own = _main_words(doubt.name), _main_words(company.name)
        if said and len(said) < len(own) and own[: len(said)] == said:
            return doubt  # "Muster" on the website of "Muster Gusstechnik GmbH" may be the parent
    return None


def _main_words(name: str) -> list[str]:
    return [w for w in _words(name) if w not in _GROUP_WORDS]


def _own_brand_follows(text: str, document: SourceDocument, company: CompanyContext) -> bool:
    """"Head of Sales Group ... / Muster auf einen Blick / 55 / Mitarbeitende": on a website shown to be the company's
    own, its brand after the other name takes the subject back. "Teil der Muster-Gruppe" does not."""
    core = _domain_core(company)
    return document.own_site and len(core) >= 4 and re.search(rf"(?<![\w\-]){re.escape(core)}(?![\w\-]|\s+(?:Gruppe|Group|Holding|Konzern))", text, re.IGNORECASE) is not None


def _same_brand(name: str, company: CompanyContext, document: SourceDocument, gap: int) -> bool:
    """"CANCOM Gruppe" in front of a sentence on cancom.de, for "Cancom GmbH": the company's own brand with a group word
    added, on a website that carries nothing but this brand. "Muster Holding" on the site of "Muster Gusstechnik" is
    not: there the group word is added to a name that is only a part of the company's."""
    if document.kind in ("press", "news", "article") or re.search(r"/(?:articles?|news|presse|press|blog)\b", urlsplit(document.url).path):
        return False  # an article names the group it reports on
    if gap < 30:
        return False  # the sentence before says it: "... Voltatron-Gruppe dar. Über 140 Mitarbeiter ...", a heading far above is only the page's brand
    said = [w for w in _words(name) if w not in _GROUP_WORDS]
    core = "".join(tokens(_domain_core(company)))
    own = [w for n in (company.name, company.legal_name) if n for w in [_words(n)] if w]
    return bool(said) and any("".join(said) == "".join(w) == core for w in own)


def _site_is_own(document: SourceDocument, company: CompanyContext, sentence: str) -> bool:
    """Schools on a city portal and subsidiaries on a group's site share a web address with their operator. An
    address that is only one part of the company's name may be the parent's, so then the page must name the company."""
    if document.own_site:
        return True
    core = "".join(tokens(_domain_core(company)))
    for known in (company.name, company.legal_name):
        words = _words(known, company)
        if not core or not words:
            continue
        if core and _entity_is(known, core):
            return True
        joined = "".join(words)
        initials = "".join(w[0] for w in words)
        if len(words) > 1 and core in words:
            # The brand plus descriptive words ("Berenberg Bank" on berenberg.de). Only a page that names the brand and
            # no other organisation with the brand in its name (a parent: "Riesen GmbH") shows the site is the company's own.
            if _names_only_own_brand(document, company, core, words):
                return True
            continue
        if joined == core or any(len(w) >= 3 and w in core for w in words) or len(initials) >= 3 and core.startswith(initials):
            return True
    # "Bauhof" on the pages of a town is a department of it. A sentence that names it is still about it.
    if core and re.search(rf"\b(?:Stadt|Gemeinde|Stadtverwaltung|Gemeindeverwaltung)\s+{re.escape(core)}\b", document.source.flat, re.IGNORECASE):
        return _mentions(sentence, company)
    return _mentions(document.source.flat, company)


# Words that add no second brand to a name: "Mankiewicz Gebr. & Co.", "Rödl & Partner", "Berenberg Bank".
_DESCRIPTOR = {"gebr", "gebrueder", "soehne", "sohn", "partner", "partners", "bank", "co", "cie", "kg", "verlag", "versicherung", "versicherungen", "kanzlei"}


def _entity_is(name: str | None, core: str) -> bool:
    """The brand of the website is the whole company, by its own name: "Muster AG Office Musterstadt" is an office of
    the Muster AG, and "Muster Mediengruppe" is the group itself. "Muster Gusstechnik" is neither."""
    form = re.match(rf"(.+?)\s+(?:{'|'.join(_ENTITY_FORMS)})(?=\s|$)", name or "")
    if form and "".join(tokens(form[1])) == core:
        return True
    words = tokens(name)
    return len(words) > 1 and words[0] == core and re.fullmatch(r"(?:[a-zäöü]+)?gruppe|group", words[-1]) is not None


_ENTITY_FORMS = ("AG", "SE", "GmbH", "KGaA", "eG")


def _names_only_own_brand(document: SourceDocument, company: CompanyContext, core: str, words: list[str]) -> bool:
    if any(w != core and w not in _DESCRIPTOR for w in words):
        return False  # "Liebherr-Baumaschinen" is a second name beside the brand, perhaps a subsidiary of it
    flat = document.source.flat
    if not re.search(rf"(?<!\w){re.escape(core)}(?!\w)", flat, re.IGNORECASE):
        return False
    return all(is_own_mention(name, company) for _, _, name in organisations(flat, company) if core in "".join(_words(name)))


def names_the_company(text: str, company: CompanyContext) -> bool:
    """Own voice or own name in the text itself."""
    if OWN_VOICE.search(text) or any(is_own_mention(o[2], company) for o in organisations(text)):
        return True
    return _mentions(text, company)


def _mentions(text: str, company: CompanyContext) -> bool:
    folded = " ".join(tokens(text))
    names = [" ".join(_words(n, company)) for n in (company.name, company.legal_name) if n]
    return any(n and re.search(rf"\b{re.escape(n)}\b", folded) for n in names)


# ------------------------------------------------------------------ places
def _is_town(name: str, company: CompanyContext) -> bool:
    return any(same_town(name, s.town) or same_town(name.split()[-1], s.town) for s in company.sites)
