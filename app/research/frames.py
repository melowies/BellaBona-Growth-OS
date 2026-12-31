"""Sentence forms that state a fact. A list of wrong wordings never ends, so support has to be positive: a sentence
that matches no form here does not support the claim, however plausible it reads."""

from __future__ import annotations

import re

from app.discovery.normalize import legal_form
from app.research.attribution import _COMMON_NOUN, _SENTENCE_WORD, is_own_mention
from app.research.claims import CompanyContext

MARK = "§"  # stands for "<number> <unit>" while a sentence is matched

# ------------------------------------------------------------------ headcount
_QUALIFIER = r"(?:über|mehr als|rund|ca\.?|circa|zirka|knapp|etwa|gut|fast|nahezu|mittlerweile|inzwischen|heute|derzeit|aktuell|zurzeit|insgesamt|more than|over|around|approximately|approx\.?|about|some|nearly|almost|>|~|\+)"
_LOWER = r"(?:(?-i:[a-zäöüß\-]+)\s+)"  # no nouns, also where the rest ignores case
# "mit über 70 Standorten in ganz Deutschland und rund 1.000 Mitarbeitern"
_AND_SITES = rf"(?:{_QUALIFIER}\s*)*(?:\d[\d.]*|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn)\s+[\w\-]+(?:\s+(?:in|an|weltweit|deutschlandweit)(?:\s+[\w\-]+){{0,2}})?\s+(?:und|and)\s+(?:{_QUALIFIER}\s*)*"
_TEAM_OF = r"(?:Teams?|Belegschaft|Mannschaft|workforce)\s+(?:von|aus|of)\s+"
_OWN = re.compile(rf"\b(?:unser\w*|our)\s+{_LOWER}{{0,4}}(?:{_TEAM_OF}{_LOWER}{{0,3}})?{_QUALIFIER}?\s*{MARK}", re.IGNORECASE)
_WE = re.compile(
    rf"\b(?:wir|we)\s+{_LOWER}{{0,3}}?(?:beschäftigen|haben|sind|zählen|umfassen|employ|have|are)\b(?P<gap>[^{MARK}]*){MARK}"
    rf"|\b(?:beschäftigen|haben|sind|zählen|arbeiten|umfassen)\s+(?:wir|bei uns|für uns)\b(?P<gap2>[^{MARK}]*){MARK}", re.IGNORECASE)
_WE_ALSO = re.compile(rf"\b(?:wir|we)\b(?:[^,{MARK}]|,\d){{0,140}}\b(?:und|and)\s+(?:beschäftigen|zählen|haben|employ|have)\b(?P<gap>[^{MARK}]*){MARK}", re.IGNORECASE)
_WE_WITH = re.compile(rf"\b(?:wir|we)\s+{_LOWER}{{0,4}}(?:mit|with)\s+(?:{_AND_SITES}|{_LOWER}{{0,5}}(?:{_TEAM_OF}{_LOWER}{{0,3}})?){MARK}", re.IGNORECASE)
_IT = re.compile(rf"\b(?:beschäftigt|zählt|hat|umfasst|besteht aus|employs|has|consists of)\b(?P<gap>[^{MARK}]*){MARK}|\b(?:ist|is)\s+(?:mit|with)\s+(?:{_AND_SITES}|{_LOWER}{{0,3}}){MARK}", re.IGNORECASE)
# "Der Landkreis bietet seinen rund 500 Mitarbeitern ..."
_ITS = re.compile(rf"^(?P<lead>[^,{MARK}]*?)\b(?-i:[a-zäöü]+t)\b(?P<gap>[^,{MARK}]{{0,40}}?)\bseine[nr]?\s+{_LOWER}{{0,4}}{MARK}", re.IGNORECASE)
_GREW_TO = re.compile(
    rf"\b(?:hat|haben)\s+(?:sich|wir uns)\b[^{MARK}]*\bzu\s+(?:einem|einer)\s+{_LOWER}{{0,4}}\w*(?:unternehmen|betrieb|firma|team|büro|agentur)\s+(?:mit|von)\s+{_LOWER}{{0,4}}{MARK}[^{MARK}]*\bentwickelt", re.IGNORECASE)
# "Im Laufe der Jahre entwickelte sich dieser Betrieb zu einem Unternehmen mit N"
_BECAME = re.compile(
    rf"^(?P<lead>[^,;{MARK}]*?)\b(?:entwickelte[nt]?|wuchs)\s+(?:sich\s+)?(?:diese[rs]?|unser\w*)\s+{_LOWER}{{0,2}}(?:betrieb|unternehmen|firma)\s+zu\s+(?:einem|einer)\s+{_LOWER}{{0,4}}\w*(?:unternehmen|betrieb|firma|team)\s+(?:mit|von)\s+{_LOWER}{{0,4}}{MARK}\W*$", re.IGNORECASE)
_ADVERB = re.compile(r"Weltweit|Insgesamt|Deutschlandweit|Bundesweit|Tagtäglich|Täglich|Gegenwärtig|Zurzeit|Momentan|Dafür|Dabei|Mehr|Zeit|Moment|Rund|Etwa|Knapp|Dazu|Aktuell")
_WORKING = (
    r"(?:arbeiten|sind|zählen|gehören|bilden|fertigen|entwickeln|sorgen|engagieren|setzen|stehen|kümmern|betreuen|gestalten|realisieren|produzieren|tragen|machen|bieten|tun"
    r"|work|are|ensure|support|make|develop|build)")
_AT_WORK = re.compile(rf"\b{_WORKING}\b(?P<gap>[^{MARK}]*){MARK}", re.IGNORECASE)
_THEY_WORK = re.compile(rf"^\W*(?:{_LOWER}|{_QUALIFIER}\s*){{0,4}}{MARK}(?P<gap>[^{MARK}]*?)\b{_WORKING}\b", re.IGNORECASE)
_OPENING = re.compile(rf"^\W*(?:mit|with|dank)\s+(?:{_AND_SITES}|{_LOWER}{{0,5}}(?:{_TEAM_OF}{_LOWER}{{0,3}})?{_QUALIFIER}?\s*){MARK}", re.IGNORECASE)
_THEN_WE = re.compile(rf"{MARK}(?:\s*,)?(?:(?!\b(?:ist|is)\b)[^,.;])*(?:,\s*(?:sind|haben|arbeiten|bieten|are)\s+|,\s+(?=we\b))?\b(?:wir|we)\b", re.IGNORECASE)  # "Mit 90 Mitarbeitern fertigen wir"
_NOUN_WITH = re.compile(rf"(?P<lead>[^{MARK}]*?)(?P<noun>[\wÄÖÜäöüß&\-]+)\s+(?:mit|with|of)\s+{_LOWER}{{0,5}}{_QUALIFIER}?\s*{MARK}", re.IGNORECASE)
_COPULA = re.compile(r"\b(?:sind|ist|als|are|is|as)\b(?P<gap>[^,.;]{0,90})$", re.IGNORECASE)
_OWN_SUBJECT = re.compile(r"\b(?:wir|uns|unser\w*|we|us|our)\b", re.IGNORECASE)
_ONE_OF = re.compile(r"\b(?:einer|eines|eine|one)\s+(?:der|of the)\b", re.IGNORECASE)
_OF_ANOTHER = re.compile(r"\b(?:einer|eines|des|teil|part)\b", re.IGNORECASE)
_MAKER_OF = re.compile(r"(\w*(?:hersteller|anbieter|spezialist|lieferant|manufacturer|supplier)) (?:von|of) (?![^,§]*\b(?:unternehmen|firmen|betriebe\w*|kunden)\b)[^,§]{1,60}?(?= (?:mit|with) )", re.IGNORECASE)
_NAME = re.compile(r"[A-ZÄÖÜ][\w&.\-]*(?:\s+(?:&\s+|und\s+)?[A-ZÄÖÜ][\w&.\-]*)*")
_FROM_TOWN = re.compile(r"\s+(?:aus|in|from)\s+[A-ZÄÖÜ][\wäöüß\-]+$")
_ATTRIBUTE = re.compile(rf"{MARK}\s+(?:umfassend|stark|groß)\w*\s+(?!team|belegschaft|mannschaft)(?-i:[A-ZÄÖÜ])", re.IGNORECASE)
# "Wir ... bündeln das Know-how von weltweit 2100 Mitarbeitern"
_COMBINED = re.compile(rf"\b(?:wir|we)\b[^{MARK}]*\b(?:bündeln|vereinen|combine)\s+(?:das|die|the)\s+(?:gesammelte\s+)?(?:Know-how|Wissen|Kompetenz\w*|Erfahrung\w*|knowledge|expertise)\s+(?:von|of)\s+{_LOWER}{{0,3}}{MARK}(?![^{MARK}]*\b(?:unternehmen|firmen|betrieben?|organisationen|kunden|partner\w*|companies|organi[sz]ations|customers|partners)\b)", re.IGNORECASE)
_GROWN = re.compile(rf"\b(?:sind|ist|are|is|has|have)\b[^,.]*\b(?:auf|to)\s+{_LOWER}{{0,4}}{MARK}\s*(?:\w+\s+)?(?:an)?(?:gewachsen|grown)|\bgrown to\s+{_LOWER}{{0,3}}{MARK}", re.IGNORECASE)
# What may stand between the verb and the number: time, place, scope and descriptions of the company.
_PLACE_PHRASE = re.compile(
    r"\b(?i:in|an|am|im|bei|at|auf)\s+(?:(?:[a-zäöüß]+|\d+)\s+){0,3}[A-ZÄÖÜ][\wäöüß\-]*(?:\s+(?:(?:in|und|bei|am|and)\s+)?[A-ZÄÖÜ][\wäöüß\-]*|,\s+[A-ZÄÖÜ][\wäöüß\-]*)*")
# "Auf der Baustelle arbeiten 900 Mitarbeiter" is about anybody. The sentence has to point at the company.
_ANCHOR = re.compile(
    r"\b(?:wir|uns|unser\w*|we|us|our|für sie|for you)\b|\b(?:standort|werk|firma|\w*unternehmen|\w*betrieb|haus|\w*sitz|\w*zentrale|niederlassung|head office|company|headquarters|plant)\b", re.IGNORECASE)
_HERE = re.compile(r"\b(?:bei|für|with|for|at) (?:uns|us)\b|\bfür Sie\b|\bfor you\b|\b(?:in|an|at|auf) (?:unser\w*|our)\b|\b(?:am|an den|an \w+) Standort\w*|\b(?:im|in der) (?:Haus|Unternehmen|Werk|Betrieb|Firma)\b")
_POOL = re.compile(r"\b(?:bekannt|registriert|vermittelt|verfügbar|geprüft|extern|ehemalig|freiberuflich|registered|freelance|former|external)\w*\b", re.IGNORECASE)  # candidates, not staff
_UNREAL = re.compile(
    r"\b(?:wenn|falls|angenommen|theoretisch|hypothetisch|hätten?|würden?|könnten?|if|would|could|suppose|imagine)\b|\b(?:sind|haben|brauchen|beschäftigen|sie)\s+(?-i:Sie)\b|\b(?-i:Sie)\s+(?:sind|haben|beschäftigen)\b|\b(?:are|do|if) you\b",
    re.IGNORECASE)
# English nouns are not capitalised, so there every word in front of the number has to be a known one.
_ENGLISH_UNIT = re.compile(r"(?:employees|colleagues|people|staff(?: members)?|team members)$", re.IGNORECASE)
_ENGLISH_WORDS = set(
    "we are a an the our is as team company firm business family owned run medium mid small sized independent leading international global with of more than over around about approximately approx"
    " nearly almost some currently today now employ employs have has in at and from consists made up together work working worldwide locations branches total number manufacturer provider supplier based located"
    " headquartered site plant headquarters office offices to grown since founded good highly qualified skilled dedicated experienced motivated committed".split())
_FOR_CUSTOMERS = re.compile(r"\bfür (?:\w+\s+)?Kunden\b", re.IGNORECASE)
_GROUP_OF = re.compile(r"\b(?:team|belegschaft|mannschaft|unternehmen|betrieb|workforce)\s+(?:von|of)\b", re.IGNORECASE)
_SINGULAR = re.compile(r"\W*(?:(?:das|the|\w+es)\s+)*", re.IGNORECASE)
_BREAK = re.compile(r"\b(?:dass|weil|wenn|ob|für|von|stolz|kunden?|partner\w*|nicht|that|for|customers?)\b", re.IGNORECASE)
_TILE_REST = re.compile(
    r"(?:\W|\b(?:weltweit|worldwide|global|insgesamt|deutschlandweit|bundesweit|total|in|an|am|im|auf|der|den|dem|und|and|at|unser\w*|our|team|standort\w*|deutschland|germany|ländern|countries|mehr|als"
    r"|über|rund|ca|circa|knapp|etwa|gut|fast|heute|aktuell|derzeit|stand|more|than|over|around|the|world|mit|welt|ganzen|sites?|locations?|approximately|approx|about|nearly|almost|some|jahre?|years|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|as of (?:\w+ )?\d{4})\b|\(\d+ ?% \w+\)|\d+(?!\d))*", re.IGNORECASE)
_NOT_STAFF = re.compile(
    r"\bpro\b|\bje\b|\bper\b|\bbald\b|\bnicht\b|\bkeine\b|\bnot\b|\bsoon\b|\b(?:durch)?schnitt\w*|\baverage|\b(?:gemeinsam|zusammen|together)\s+(?:mit|with)\s+(?!(?:(?-i:[a-zäöüß.]+)\s+){0,4}§)"
    r"|\b(?:wachsen|wächst)\s+auf\b|\bumfrage|\bteilnehm|\bnahmen\b|\bsurvey|\b(?:bei|in)\s+(?:\w+\s+){0,2}(?:kunden|partner\w*|mitglieds\w*)\b|\b\w*(?:gewerbe|industrie|technologie)(?:park|gebiet)\w*|\bbranche\b"
    r"|\b(?:partner|kunden|tochter|mutter|schwester|nachbar|zuliefer)(?:betrieb|unternehmen|firma|gesellschaft|team|konzern)\w*"
    r"|§\s+(?:unser\w*|ihrer|von|aus)\s+(?:\w+\s+)?(?:kunden|partner\w*|mitglied\w*|customers|partners)\b"
    r"|\b(?:bei|an|unter|among)\s+(?!uns\b)(?:(?-i:[a-zäöüß.]+)\s+){0,3}§|§\s+(?:an weiteren|im (?:publikum|verband|verein|netzwerk)|als\b|und (?:ehemalige|partner|rentner|freiberufler|freelancer))", re.IGNORECASE)
# "Wir haben 900 Mitarbeiter entlassen": the verb is the participle, not "haben".
_PERFECT = re.compile(r"\b(?:haben|habe|hat|have|has)\b", re.IGNORECASE)
_PARTICIPLE = re.compile(r"\b(?!gewachsen|gemeinsam|gerne|genau|gesamt|gesellschaft)(?:(?:aus|ein|ab|an|auf|um|weiter|fort)?ge[a-zäöü]{3,}(?:t|en)|(?-i:(?:über|unter|ver|be|ent|er|zer)[a-zäöüß]{3,}(?:t|en))|\w*(?:nommen|sprochen|schrieben)|entlassen|\w+iert|verloren|überzeugt|erreicht|unterstützt|begleitet|trained|laid off|dismissed)\s*[.!]?$", re.IGNORECASE)
# "900 Mitarbeiter verschiedener Firmen". With "unsere" in front of the number it is about products or nations.
_VARIOUS = re.compile(r"\bverschiedene[rn]?\b", re.IGNORECASE)
_OURS = re.compile(rf"\b(?:unser\w*|our)\s+{_LOWER}{{0,3}}{_QUALIFIER}?\s*{MARK}(?!\s+(?:in|von|aus|bei|of|from|at)?\s*verschiedene[rn]?\s+(?:\w*unternehmen|\w*firmen|\w*betriebe))", re.IGNORECASE)
# "Gegründet von drei Studenten im Jahr 2000 ist <company> ... und zählt heute N": how it began does not name another subject.
_FOUNDED = re.compile(rf"^\W*(?:gegründet|founded)\b[^,.;{MARK}]{{0,80}}?(?=\b(?:ist|hat|beschäftigt|zählt|is|has|employs)\b)", re.IGNORECASE)
# "Mustertec zählt Konzerne und den Mittelstand zu den Kunden und beschäftigt heute N": the clients are the object, the company still the subject.
_CLIENT_LIST = re.compile(r"\b(?:zählt|zählen)\b[^.;§]*?\bzu\s+(?:den|seinen|ihren|unseren)\s+(?:\w+\s+)?Kunden\b", re.IGNORECASE)
_DEPARTMENTS = re.compile(r"\bin (?:den )?verschiedenen (?:\w*abteilungen|\w*bereichen|teams)\b", re.IGNORECASE)
# "Unser Firmensitz ist Musterdorf, wo über 120 Fachkräfte täglich ihr Können einbringen"
_OWN_SEAT = r"\bunser\w*\s+(?:\w*sitz|\w*zentrale|stammwerk|hauptwerk|werk|standort|niederlassung)\b"
_SEAT_WHERE = re.compile(
    rf"{_OWN_SEAT}[^.;:{MARK}]{{0,60}},\s*(?:wo|an dem|in dem|an der|in der|where)\s+(?:{_LOWER}|{_QUALIFIER}\s*){{0,4}}{MARK}[^{MARK}]*\b(?:arbeiten|einbringen|beschäftigt|beschäftigen|tätig sind|fertigen|produzieren|entwickeln|work)\b", re.IGNORECASE)
_SEAT_WITH = re.compile(rf"\b(?:befindet sich|liegt|ist)\s+{_OWN_SEAT}\s+(?:mit|with)\s+(?:einem\s+)?(?:{_TEAM_OF})?(?:{_LOWER}|{_QUALIFIER}\s*){{0,3}}{MARK}", re.IGNORECASE)
# "500 Mitarbeitende am Hauptsitz in Musterstadt, Deutschland" as a fact of its own
_AT_SEAT = re.compile(rf"\W*(?:{_QUALIFIER}\s*)?{MARK}\s+(?:am|an unserem|in unserer|in der|at our|at the)\s+(?:Hauptsitz|Firmensitz|Stammsitz|Stammwerk|Unternehmenszentrale|Firmenzentrale|Zentrale|headquarters)(?:\s+(?:in|im)\s+(?-i:[A-ZÄÖÜ])[\w\- ]{{1,40}}(?:,\s*(?:Deutschland|Germany))?)?\W*", re.IGNORECASE)
_ON_SITE_TILE = re.compile(rf"[^{MARK}]*{MARK}\s*\(?(?:vor Ort|on[- ]site)\W*", re.IGNORECASE)
# "At our headquarters in Musterstadt a good 90 employees develop": the English order of "An unserem Stammsitz entwickeln N".
_SEAT_FIRST = re.compile(
    rf"^\W*(?:at|in)\s+our\s+(?:headquarters|head office|main (?:site|plant)|plant|site)(?:\s+(?:in|near)\s+(?-i:[A-Z])[\w\-]+)?,?\s+(?:(?:a good|{_QUALIFIER})\s+)?{MARK}\s+(?:work|develop|design|manufacture|produce|make)\b", re.IGNORECASE)
_OTHER_OWNER = re.compile(rf"{MARK}\s+(?:der|des|von|vom|of)\s+(?:the\s+)?(?P<owner>[A-ZÄÖÜ][\wäöüß\-]+)")


def _without_name(text: str, company: CompanyContext, instead: str = " ") -> str:
    text = _NAME.sub(lambda m: instead if is_own_mention(m.group(), company) else m.group(), text)
    # A name in lower case is found only as it is written.
    short = company.name.replace(legal_form(company.name) or "\0", "").strip()
    return re.sub(rf"(?<!\w){re.escape(short)}(?!\w)", instead, text) if len(short) >= 4 else text


def _plain(gap: str, towns: tuple[str, ...], *, is_subject: bool = False) -> bool:
    """Only time, place, scope or a description of the company: between the verb and the number, or as the subject."""
    gap = re.sub(r"\([^)]*\)", " ", _GROUP_OF.sub(" ", gap))
    if is_subject:
        gap = _FOR_CUSTOMERS.sub(" ", gap)
    if not is_subject and _BREAK.search(gap) or len(gap) > 140:
        return False
    rest = _PLACE_PHRASE.sub(" ", gap)
    names = [w for w in re.findall(r"[^\W\d_][\w\-]*", rest) if w[0].isupper()]
    return all(_COMMON_NOUN.search(w) or _SENTENCE_WORD.fullmatch(w) or w in towns or w in ("Stand", "Für") or _ADVERB.fullmatch(w) for w in names)


# "Heute sorgen mehr als 1.800 Mitarbeiter dafür, dass ..." names nobody. Only what stands before it can say whose they are.
_NOBODY_NAMED = re.compile(
    rf"^\W*(?:(?:heute|aktuell|derzeit|mittlerweile|inzwischen|insgesamt|weltweit|today|currently)\s+)?(?:(?:sorgen|bilden|entwickeln|fertigen|bringen|tragen|leisten|engagieren sich|kümmern sich|setzen sich|ensure|make sure)\s+(?:{_LOWER}|{_QUALIFIER}\s*){{0,4}}{MARK}"
    rf"|(?:{_LOWER}|{_QUALIFIER}\s*){{0,4}}{MARK}\s+(?:sorgen|bilden|entwickeln|fertigen|bringen|tragen|leisten|engagieren|kümmern|setzen|ensure|make sure)\b)", re.IGNORECASE)
_ABOUT_OTHERS = re.compile(
    r"\b(?:\w*kunde\w*|\w*partner\w*|\w*lieferant\w*|mandant\w*|auftraggeber\w*|referenz\w*|projekt\w*|mitglied\w*|verband\w*|netzwerk\w*|übernommen|übernahme|berat\w*|begleit\w*|betreu\w*|unterstütz\w*"
    r"|beliefer\w*|schul(?:en|t|ten)|gebaut|errichtet|ausgestattet|clients?|customers?|suppliers?|members?|acquired|advis\w*|support\w*|train(?:ed|s)?|helped|project\w*)\b", re.IGNORECASE)


def about_the_company(before: str, company: CompanyContext) -> bool:
    """Whether the sentence in front speaks of the company and of nobody else."""
    return not _ABOUT_OTHERS.search(before) and (_OWN_SUBJECT.search(before) is not None or _without_name(before, company) != before)


def states_headcount(sentence: str, start: int, end: int, company: CompanyContext, *, continues: bool = False, at_site: bool = False) -> bool:
    """Whether the sentence says that these people are the staff. `start` and `end` span number and unit. `continues`:
    the text in front of the sentence is about the company. `at_site`: it names the company's site that is meant."""
    towns = tuple(site.town for site in company.sites)
    sentence = sentence.replace(MARK, " ")  # "§ 35a GmbHG" on the page must not pass for the number
    if sentence.rstrip().endswith("?") or _UNREAL.search(sentence) or _POOL.search(sentence[start:end]):
        return False
    if _ENGLISH_UNIT.search(sentence[start:end]) and set(re.findall(r"\b[a-z]+\b", sentence[:start])) - _ENGLISH_WORDS:
        return False
    clause_end = re.search(r"[;!?]|, (?:und|die|der|das|which|who)\b", sentence[end:])
    text = sentence[:start] + MARK + (sentence[end: end + clause_end.start()] if clause_end else sentence[end:])
    text = _FOUNDED.sub("", _MAKER_OF.sub(r"\1", text))
    text = _CLIENT_LIST.sub(" ", text)
    if _VARIOUS.search(_DEPARTMENTS.sub(" ", text)) and not _OURS.search(text):
        return False
    if _NOT_STAFF.search(_without_name(text, company, "uns")) or _ATTRIBUTE.search(text):
        return False
    owner = _OTHER_OWNER.search(text)
    if owner and not _COMMON_NOUN.search(owner["owner"]) and owner["owner"] not in ("Stadt", "Welt"):
        return False
    grown = _GREW_TO.search(text)
    if grown:
        lead = text[: grown.start()]
        about_us = _OWN_SUBJECT.search(grown.group()) is not None or _about_us(lead, company)
        return about_us and _plain(_without_name(lead, company), towns, is_subject=True)
    if _PERFECT.search(text) and _PARTICIPLE.search(text.rstrip()):
        return False
    if _OWN.search(text) or _COMBINED.search(text) or _GROWN.search(text) or _TILE_REST.fullmatch(text.replace(MARK, " ")):
        return True
    if continues and _NOBODY_NAMED.search(text) and not re.search(r"\b(?:in|an|am|bei|auf|at)\s+(?-i:[A-ZÄÖÜ])", text.split(MARK)[0], re.IGNORECASE):
        return True
    if at_site and (_THEY_WORK.search(text) or _ON_SITE_TILE.fullmatch(text)):
        return True
    if _AT_SEAT.fullmatch(text) or _SEAT_WHERE.search(text) or _SEAT_WITH.search(text) or _SEAT_FIRST.search(text):
        return True
    if _BECAME.search(text) or _verb_governs(text, company, towns) or _WE_WITH.search(text):
        return True
    if _OPENING.match(text) and (_THEN_WE.search(text) or _then_company(text, company)):
        return True
    its = _ITS.match(text)
    if its and _about_us(its["lead"], company):
        return _plain(_without_name(its["lead"], company), towns, is_subject=True) and _plain(its["gap"], towns)
    return _company_with(text, company, towns)


def _about_us(text: str, company: CompanyContext) -> bool:
    return _OWN_SUBJECT.search(text) is not None or _without_name(text, company) != text


def _verb_governs(text: str, company: CompanyContext, towns: tuple[str, ...]) -> bool:
    """"Wir beschäftigen N", "<company> hat N", "am Standort arbeiten N", "N arbeiten bei uns"."""
    anchored = _ANCHOR.search(text) is not None or _without_name(text, company) != text
    behind = text.split(MARK, 1)[1]
    patterns = [_WE, _WE_ALSO, _IT] + [_AT_WORK] * anchored + [_THEY_WORK] * (_HERE.search(text) is not None)
    for pattern in patterns:
        for m in pattern.finditer(text):
            subject = text[: m.start()]
            if pattern in (_IT, _AT_WORK) and not _plain(_without_name(subject, company), towns, is_subject=True):
                continue  # "Unser Lieferant beschäftigt 900 Mitarbeiter"
            if pattern is _IT and not _about_us(subject, company) and _about_us(behind, company):
                continue  # "Die Firma beschäftigt 900 Mitarbeiter und nutzt Produkte der <company>"
            gap = m.groupdict().get("gap") or m.groupdict().get("gap2") or ""
            if re.search(r"\b(?:haben|hat|have|has)\b", m.group(), re.IGNORECASE) and re.search(r"\b(?:mit|with)\b", gap):
                continue  # "Wir haben ein Unternehmen mit 900 Mitarbeitern übernommen"
            if _plain(_without_name(gap, company), towns):
                return True
    return False


def _company_with(text: str, company: CompanyContext, towns: tuple[str, ...]) -> bool:
    """"<company> mit N", "wir sind ein Betrieb mit N", "Mittelständisches Unternehmen mit N"."""
    noun = _NOUN_WITH.match(text)
    if not noun:
        return False
    holder = _FROM_TOWN.sub("", noun["lead"] + noun["noun"])
    names = _NAME.findall(holder)
    if names and holder.endswith(names[-1]) and is_own_mention(names[-1], company):
        return _plain(_without_name(holder, company), towns, is_subject=True)
    word = holder.split()[-1]
    if not _COMMON_NOUN.search(word):
        return False
    lead = holder[: -len(word)]
    copula = _COPULA.search(lead)
    if copula:
        is_role = copula.group().lower().startswith(("als", "as"))
        if is_role and not (_THEN_WE.search(text) or _then_company(text, company) or _OWN_SUBJECT.search(lead)):
            return False  # "Als Unternehmen mit 900 Mitarbeitern brauchen ..."
        gap = _ONE_OF.sub(" ", copula["gap"])
        subject = _without_name(lead[: copula.start()], company)
        return not _OF_ANOTHER.search(gap) and _plain(gap, towns) and _plain(subject, towns, is_subject=True)
    # "Unternehmen mit 50 Mitarbeitern" alone may be the customers, and with a verb behind it, it is anybody.
    alone = _TILE_REST.fullmatch(_PLACE_PHRASE.sub(" ", text.split(MARK, 1)[1])) is not None
    return alone and bool(_SINGULAR.fullmatch(lead)) and (bool(lead.strip()) or not word.lower().endswith("unternehmen"))


def _then_company(text: str, company: CompanyContext) -> bool:
    """"Mit 90 Mitarbeitern ist die Mustertec GmbH ...": the first name behind the number is the company's."""
    names = [n for n in _NAME.findall(_PLACE_PHRASE.sub(" ", text.split(MARK, 1)[1])) if not _COMMON_NOUN.search(n)]
    return bool(names) and is_own_mention(names[0], company)


# ------------------------------------------------------------------ canteen, meals, benefits
_STAFF = r"(?:unser\w*|alle[nr]?|eigene[nr]?|our|all)\s+(?:\w+\s+)?(?:mitarbeit\w*|beschäftigt\w*|kolleg\w*|angestellt\w*|team\w*|employees|staff|colleagues)"
_TO_STAFF = r"(?:unseren|unserem|allen|jedem|für (?:unsere?|alle|jeden)|for (?:our|all))\s+(?:\w+\s+)?(?:mitarbeit\w*|beschäftigt\w*|kolleg\w*|angestellt\w*|team\w*|employees|staff|colleagues)"
_GIVES = r"(?:biete\w*|versorg\w*|übernehm\w*|zahl\w*|offer\w*|provide\w*)"
_GIVEN = r"(?:erh[aä]lt\w*|bekomm\w*|profitier\w*|genieß\w*|bekocht|verpflegt|steh(?:t|en)|essen|gibt|haben (?:\w+ )?(?:zugang|anspruch|\d+)|enjoy|get|receive|have)"
_FOR_STAFF = re.compile(rf"\bvon Kolleg\S+ für Kolleg|\bby colleagues for colleagues\b|{_STAFF}.*\b{_GIVEN}\b|\b{_GIVEN}\b.*{_STAFF}|\b{_GIVES}\b.*{_STAFF}|{_TO_STAFF}", re.IGNORECASE)
_NO_FACT = re.compile(r"\b(?:hatten?|gab es|wünsch\w*|möchten|forder\w*|verlang\w*|gewerkschaft|fehlt|suchen|eigene kosten|gegenüber|had|wish\w*|used to)\b", re.IGNORECASE)
_WE_HAVE = re.compile(r"\b(?:wir|we)\s+(?:haben|have)\s+(?:\w+\s+){0,3}(?:\w*kantine|\w*restaurant|canteen|cafeteria)\s*(?:[.,!]|$)", re.IGNORECASE)
_OFFER = re.compile(r"\b(?:wir bieten|bieten wir|bei uns|das erwartet|dich erwartet|sie erwartet|eigene[nr]?|unsere[mnr]?|we offer|you get|our own)\b", re.IGNORECASE)
_STAFF_ONLY = re.compile(
    r"tage urlaub|urlaubstage|jobrad|gleitzeit|unbefristet|weihnachtsgeld|urlaubsgeld|home-?office|arbeitszeiten|altersvorsorge|13\. gehalt|days of vacation", re.IGNORECASE)
_OFFER_HEADING = re.compile(
    r"wir (?:dir |ihnen |unseren mitarbeit\w* )?bieten|\bbietet (?:ihnen|dir|euch)\s*:|bieten wir|benefits|(?:deine|ihre) vorteile|erwartet (?:dich|sie)|(?:dich|sie) erwartet|vorteile für mitarbeit|what we offer|we offer|perks", re.IGNORECASE)
_SELLS = re.compile(r"\b(?:liefer\w*|beliefer\w*|verkauf\w*|vertreib\w*|plan(?:en|t)|bau(?:en|t)|reparier\w*|berat\w*|referenz\w*|kunden|events|schulen|deliver\w*|sell\w*|customers)\b", re.IGNORECASE)


def offered_to_staff(sentence: str, before: str, near: str, *, staff_page: bool) -> bool:
    """The company gives it to its own people: said in the sentence, or listed under an offer on a page for staff or
    among things only staff gets."""
    if _NO_FACT.search(sentence) or _SELLS.search(sentence):
        return False
    if _WE_HAVE.search(sentence):
        return True
    if _FOR_STAFF.search(sentence) and not re.search(r"\bIhre?[nmrs]?\b|\bIhnen\b|\bunserer Kunden\b", sentence):
        return True
    items = {m.lower() for m in _STAFF_ONLY.findall(near)}
    if staff_page and len(items) >= 3:
        return True  # a list of what only staff gets, on a page for staff
    return (staff_page or len(items) >= 2) and bool(_OFFER.search(sentence) or _OFFER_HEADING.search(before[-600:]))


# ------------------------------------------------------------------ hiring, signals, sites, industry
_SEEKING = r"(?:suchen(?: wir)?|sucht|gesucht:?|looking for|hiring)\s+(?:\w+\s+){0,4}?(?:einen?|eine[nr]?|dich als|sie als|an?)\s+(?:\w+\s+){0,2}?"
_FILLED = re.compile(r"bereits besetzt|nicht mehr verfügbar|position (?:is |has been )?filled|no longer available|stelle ist (?:schon )?besetzt|(?:stelle|position)\s+(?:ist\s+)?(?:bereits\s+)?vergeben", re.IGNORECASE)
_JOB_WORD = re.compile(
    r"(?:er|erin|ist|istin|eurin?|entin?|orin?|antin?|kraft|kräfte|mann|frau|männer|leitung|hilfe|azubis?|auszubildende\w*|angestellte\w*|beauftragte\w*|manager|engineer|developer|assistant)\b", re.IGNORECASE)
_NO_JOB = re.compile(r"partner|lieferant|händler|investor|sponsor|käufer|mieter|vermieter|nachfolger|kunde|hersteller|anbieter|dienstleister|supplier|customer|computer|drucker|container|server|scanner|hänger|rechner", re.IGNORECASE)
_JOB_TERMS = re.compile(r"nächstmöglich|verstärkung|unser\w* team|ab sofort|vollzeit|teilzeit|unbefristet|bewerb|(?:full|part)[- ]time|our team|apply", re.IGNORECASE)


def is_job(value: str) -> bool:
    return _JOB_WORD.search(value) is not None and not _NO_JOB.search(value)


def seeks(value: str, sentence: str) -> bool:
    """"Wir suchen zum nächstmöglichen Zeitpunkt einen Buchhalter". Things and partners are wanted too, so without
    (m/w/d) the sentence needs the terms of a job as well."""
    if is_job(value) and re.search(r"\b(?:wir suchen|gesucht|we are hiring)\s*:\s*" + re.escape(value), sentence, re.IGNORECASE):
        return True  # "WIR SUCHEN: LKW-Fahrer C/CE"
    return is_job(value) and _JOB_TERMS.search(sentence) is not None and re.search(_SEEKING + re.escape(value) + r"(?!-)\b", sentence, re.IGNORECASE) is not None and not re.search(
        r"\bfür (?:unsere )?kunden\b|\bals (?:\w+ )?(?:partner|lieferant|subunternehmer|dienstleister)\w*\b", sentence, re.IGNORECASE)


# "wurde vergeben", "suchen keinen Koch", "no longer looking for", and titles that only serve as an example.
NOT_OPEN = re.compile(
    r"\b(?:wurde|ist|sind|konnte)\b[^.]{0,30}\b(?:vergeben|besetzt|geschlossen|deaktiviert)\b|\b(?:has|have) been filled\b|\bno longer (?:open|available|looking|hiring|seeking)\b|\bnot (?:currently )?(?:looking|hiring)\b"
    r"|\bsuchen\b[^.]{0,30}\b(?:keine[nrs]?|nicht)\b|\bnicht mehr\b|\bfreut sich auf\b|\blooks forward to\b|\b(?:example|beispiel(?:e|haft)?|muster(?:vorlage|anzeige)|vorlage|template|so (?:schreiben|formulieren)|how to write)\b", re.IGNORECASE)


_OFFERS = re.compile(
    r"\b(?:suchen|sucht|gesucht|such[et]?|bewirb|bewerb\w*|stellen\b[^.]*\bein|einstell\w*|verstärk\w*|werde[n]?|komm|starte|dein\w*|du|ihr\w*|sie|offen\w*|ab sofort|vakan\w*|looking for|seek\w*|hiring|recruiting|join|apply|wanted|you\w*|open|vacan\w*)\b", re.IGNORECASE)
_SAYS_SOMETHING = re.compile(r"\b(?:ist|sind|war|waren|wurde|macht|hat|haben|kümmert|sorgt|is|are|was|were|does|has|have|been)\b|[!?]\W*$|\b(?:glückwunsch|willkommen|congratulations|welcome)\b", re.IGNORECASE)


def offers_position(sentence: str, year: int) -> bool:
    """A title on its own, or a sentence that looks for somebody. "Unser Koch (m/w/d) ist gefunden" does neither."""
    if NOT_OPEN.search(sentence) or any(int(y) > year + 1 for y in re.findall(r"\b20\d\d\b", sentence)):
        return False
    return _OFFERS.search(sentence) is not None or _SAYS_SOMETHING.search(sentence) is None


def is_filled(text: str) -> bool:
    return _FILLED.search(text) is not None


_ACT = r"(?:eröffne\w*|bezieh\w*|bezogen|zieh\w*|umgezogen|umziehen|erweiter\w*|wachs\w*|wuchsen|gewachsen|investier\w*|expandier\w*|open\w*|mov\w*|expand\w*|grow\w*|grew|invest\w*|erhöh\w*|vergrößer\w*)"
_OWN_ACT = re.compile(
    rf"\b(?:wir|we)\s+(?:\w+\s+){{0,10}}?{_ACT}\b|\b{_ACT}\s+(?:wir|we)\b"
    r"|\b(?:unser\w*|our)\s+(?:\w+\s+){0,2}?(?:standort|neubau|gebäude|werk|büro|halle|firmensitz|zentrale|niederlassung|umzug|erweiterung\w*|investition\w*|team|building|office|site|plant|headquarters)\b",
    re.IGNORECASE)
_FOR_OTHERS = re.compile(r"\b(?:Ihre?[nmrs]?|your)\b|\bfür (?:die stadt|unsere kunden|kunden|den kunden)\b|\b(?:kunde|kunden|bauherr\w*|auftraggeber\w*|begleiten|customers?|[Rr]eferenz\w*)\b|\bfür die [^,.]{2,40}\b(?:AG|GmbH|SE|KG)\b|\b[Mm]it (?:unseren|ihren|den) (?:\w+ )?(?:Kunden|Partnern|Aufgaben|Herausforderungen)\b|\bwachsen an\b|\bwächst über\b|\b(?:neben|gegenüber|nahe) (?:unser\w*|our)\b")


def own_step(sentence: str, *, named: bool) -> bool:
    """The company itself opens, moves, grows or invests. `named`: the sentence uses the company's own name."""
    if _FOR_OTHERS.search(sentence):
        return False
    return bool(_OWN_ACT.search(sentence)) or named and re.search(rf"\b{_ACT}\b", sentence, re.IGNORECASE) is not None


_OWN_SITE = re.compile(
    r"\b(?:unser\w*|our)\s+(?:\w+\s+){0,3}?(?:standort\w*|niederlassung\w*|\w*sitz|zentrale|werk\w*|büro\w*|filiale\w*|geschäftsstelle\w*|stammhaus|produktion\w*|fertigung\w*|site\w*|office\w*|plant\w*|location\w*|headquarters)\b"
    r"|\b(?:mit |haupt|firmen|stamm)?sitz\s+in\b|\bansässig\b|\bbased in\b|\bmit\s+(?:\w+\s+)?(?:standorten|niederlassungen|büros)\s+in\b"
    r"|\b(?:wir|we)\s+(?:sind|arbeiten|fertigen|produzieren|entwickeln|betreiben|unterhalten|operate|are|manufacture)\b|\b(?:wir|we)\s+(?:haben|have)\s+(?:\w+\s+){0,3}?(?:standort|niederlassung|büro|werk|filiale|office|site|plant)\w*", re.IGNORECASE)
_WORKED_THERE = re.compile(r"\b(?:gebaut|errichtet|geliefert|saniert|montiert|installiert|ausgestattet|eingerichtet|renoviert|beliefert|betreut|geplant|unterwegs|fährt|fahren|besuch\w*|projekt\w*|wie (?:das|die|der|unser\w*)|built|installed|delivered)\b", re.IGNORECASE)


_AWAY = r"\b(?:von|nach|vor|bis|nahe|from|near|to|of|zwischen|between)\s+(?:[A-ZÄÖÜ][\w\-]+ (?:und|and) )?"


def own_site(sentence: str, town: str, *, named: bool) -> bool:
    """A site the company has, not one it built, visits or supplies. A short label ("Werk Musterstadt") counts."""
    if _WORKED_THERE.search(sentence) or re.search(_AWAY + re.escape(town), sentence):
        return False
    label = len(sentence.split()) <= 6 and not re.search(r"[.!?]$", sentence.strip())
    return label or named or _OWN_SITE.search(sentence) is not None


_MAKES = re.compile(
    r"\b(?:entwickel\w*|produzier\w*|fertig(?:en|t)|herstell(?:en|t)|stell(?:en|t)\b.*\bher|liefer(?:n|t)|biete[nt]?|spezialis\w*|vertreib\w*|plan(?:en|t)|bau(?:en|t)|betreib\w*|berat(?:en|et)"
    r"|kernkompetenz\w*|vermarkt\w*|manufactur(?:es?|ing)|develop\w*|produc(?:es?|ing)|provid(?:es?|ing)|suppl(?:y|ies)|speciali\w*|offers?)\b", re.IGNORECASE)
_MAKER = r"\w*(?:anbieter|hersteller|dienstleister|spezialist\w*|expert\w*|unternehmen|betrieb|agentur|büro|händler|manufacturer|supplier|provider|company)\b"
_IS_MAKER = re.compile(rf"\b(?:sind|ist|als|ihre?|are|is|as|your)\b[^,.;]*?{_MAKER}", re.IGNORECASE)
_ABOUT_CUSTOMERS = re.compile(
    r"\b(?:beraten|unterstützen|betreuen|schulen|support|advise)\s+(?:\w+\s+){0,2}?(?:\w*hersteller|unternehmen|betriebe|\w*anbieter|manufacturers|companies)\b|\bbeliefer\w*|\bkunden\s+(?:sind|kommen|aus)\b|\b(?:für|for)\s+(?:\w+\s+)?(?:hersteller|unternehmen|betriebe|anbieter|manufacturers|companies)\b|\bunsere\s+(?:kunden|partner|lieferanten)\b|\bour (?:customers|clients|partners)\b", re.IGNORECASE)


def states_business(sentence: str, value: str) -> bool:
    """What the company makes or is. "Hersteller von X" without a verb is a label; with "wir nutzen" it is a supplier."""
    word = re.escape(value)
    if _ABOUT_CUSTOMERS.search(sentence) or re.search(rf"\b(?:aus|mit|from|with) (?:der|dem|den|the) (?:\w+ )?{word}", sentence, re.IGNORECASE):
        return False
    served = re.search(rf"(\w+) (?:für|for) (?:[^,.;]*\s)?{word}", sentence, re.IGNORECASE)
    if served and not re.fullmatch(_MAKER, served.group(1), re.IGNORECASE):  # "Spezialist für X" is in X, "Software für X" is not
        return False
    label = len(sentence.split()) <= 10 and not re.search(r"\b(?:wir|we|uns|us)\b", sentence, re.IGNORECASE)
    return bool(_MAKES.search(sentence) or _IS_MAKER.search(sentence) or label and re.search(_MAKER, sentence, re.IGNORECASE))
