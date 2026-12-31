"""Meals, benefits, ways of working, the list of sites and the state of the company: what the wording has to say.

Shared by the Phase 4A checks (app/research/validate.py) and the wider values of Phase 4C. Missing evidence is never read
as "no": a value is only accepted if a sentence states it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from app.research.attribution import OWN_VOICE, client_problem, organisations, owner_problem
from app.research.claims import CompanyContext
from app.research.dates import dates_in
from app.research.documents import SourceDocument
from app.research.frames import _WORKED_THERE, _without_name

Problem = tuple[str, str]
MAX_SENTENCE = 1_500  # longer text without an end of a sentence is no statement

CANTEEN = r"(?:betriebs|werks|firmen|mitarbeiter|haus)?(?:kantine|canteen|cafeteria)\b|(?:betriebs|mitarbeiter|personal|presse|werks)restaurant\b|\bcasino\b|staff restaurant"
NEGATED = re.compile(r"\b(?:kein(?:e[nrms]?)?|nicht|ohne|weder|leider|no|not|without|don't|doesn't)\b", re.IGNORECASE)
_LUNCH = r"(?:mittag\w*|lunch\w*|essen\b|speisen|verpfleg\w*|mahlzeit\w*|meals?|gerichte?n?|kantine\w*|betriebsrestaurant\w*|canteen|cafeteria)"

# ------------------------------------------------------------------ meals
MEAL_KINDS = ("canteen", "external_provider", "shared_meals", "subsidy", "no_canteen", "dissatisfaction")
_NO_CANTEEN = re.compile(rf"\b(?:kein(?:e[nr]?)?|ohne|no|without)\s+(?:\w+\s+){{0,2}}(?:{CANTEEN})|\b(?:nicht|not)\b[^.]{{0,40}}(?:{CANTEEN})", re.IGNORECASE)
_SUBSIDY = re.compile(
    r"(?:essens|mittags|verpflegungs|kantinen|menü|lunch|mahlzeiten)-?\s?(?:zuschuss|zuschüsse|geld|gutschein\w*|marken|schecks?|zulage|voucher\w*|subsid\w*|allowance)"
    r"|(?:zuschuss|zuschüsse|bezuschusst\w*|subventioniert\w*|vergünstigt\w*|subsidi[sz]ed|discounted)\b[^.\n]{0,40}(?:mittag|essen|verpflegung|lunch|meal|kantine)|meal (?:voucher|allowance|subsid)\w*|\bedenred\b|\bsodexo\b|\blunchit\b|\bhrmony\b", re.IGNORECASE)
_PROVIDER = re.compile(
    rf"(?:\bcaterer\b|catering-?\s?(?:partner|service|firma|unternehmen|anbieter|company|provider)|\blieferdienst|\blieferservice|food truck|kühlschrank von|essensautomat)"
    rf"|{_LUNCH}[^.]{{0,60}}?\b(?:geliefert|angeliefert|delivered|supplied|betrieben von|betreibt|operated by|run by|provided by)\b|\b(?:liefert|beliefert|delivers|supplies|betreibt|bekocht)\b[^.]{{0,60}}?{_LUNCH}", re.IGNORECASE)
_SHARED = re.compile(
    r"(?:gemeinsam\w*|kostenlos\w*|kostenfrei\w*|frisch\w*|täglich\w*|regelmäßig\w*|wöchentlich\w*|gratis|free|warme[snr]?|weekly|shared|daily)\s+(?:\w+\s+){0,2}(?:mittagess\w*|lunch\w*|mittagstisch|mittagspause mit essen|meals?|essen\b)"
    r"|\b(?:team-?\s?lunch\w*|company lunch\w*|lunch together|mittagstisch|mittagsverpflegung|kochen (?:wir )?(?:gemeinsam|zusammen|selbst))|mittagess\w*[^.]{0,30}(?:gekocht|spendiert|inklusive|übernehmen|gemeinsam)", re.IGNORECASE)
_UNHAPPY = re.compile(
    rf"{_LUNCH}[^.]{{0,70}}?\b(?:unzufrieden\w*|beschwer\w*|beklag\w*|zu teuer|wenig auswahl|schlecht\w*|bemängel\w*|kritisier\w*|complain\w*|dissatisf\w*|unhappy|poor|too expensive)\b"
    rf"|\b(?:unzufrieden\w*|beschwer\w*|beklag\w*|bemängel\w*|kritisier\w*|complain\w*|dissatisf\w*|unhappy)\b[^.]{{0,70}}?{_LUNCH}", re.IGNORECASE)
_NOT_OURS = re.compile(r"in der nähe|in der umgebung|nebenan|benachbart|fußläufig|in der nachbarschaft|nearby|next door|kantinen\b|hotelgäste|unsere gäste|öffentlich|teilnehmer\w*|participants?|\bseminar\w*", re.IGNORECASE)
_NO_MEAL = re.compile(r"\b(?:lunch ?& ?learn|tennis-?ess\w*|essen \(|stadt essen|in essen\b(?! und))", re.IGNORECASE)


def meal_kind(sentence: str) -> tuple[str, int, int] | None:
    """The kind the wording states, with the place of the words. The method's own answer is not read."""
    if len(sentence) > MAX_SENTENCE or _NO_MEAL.search(sentence):
        return None
    for kind, pattern in (("dissatisfaction", _UNHAPPY), ("no_canteen", _NO_CANTEEN), ("subsidy", _SUBSIDY), ("canteen", re.compile(CANTEEN, re.IGNORECASE)),
                          ("external_provider", _PROVIDER), ("shared_meals", _SHARED)):
        hit = pattern.search(sentence)
        if hit:
            return kind, hit.start(), hit.end()
    return None


def not_own_meal(sentence: str, kind: str) -> Problem | None:
    if kind not in ("no_canteen", "dissatisfaction") and NEGATED.search(sentence):
        return "meaning", "the sentence contains a negation"
    return ("meaning", "it is not the company's own arrangement") if _NOT_OURS.search(sentence) else None


# ------------------------------------------------------------------ benefits
def category_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    """ "*" allows any beginning or ending of a word."""
    parts = [re.escape(w.strip("*")).replace(r"\ ", r"[\s\-]") for w in words]
    return re.compile("|".join(
        (r"(?<!\w)" if not w.startswith("*") else r"\w*") + p + (r"\w*" if w.endswith("*") else r"(?!\w)") for w, p in zip(words, parts, strict=True)), re.IGNORECASE)


def benefit_category(text: str, categories: Mapping[str, tuple[str, ...]]) -> str:
    """The first category of the configured list that fits, or "other", which earns no points."""
    return next((name for name, words in categories.items() if category_pattern(words).search(text)), "other")


# ------------------------------------------------------------------ way of working
WORK_TYPES = ("production", "laboratory", "warehouse", "shifts", "office_first", "fully_remote")
_OWN = r"\b(?:unser\w*|eigene[nrsm]?|our(?: own)?|hauseigene[nrsm]?|in-house)\s+(?:[\w\-]+\s+){0,2}?"
_WORK = {
    "shifts": re.compile(
        r"\b(?:\w*schicht(?:arbeit|betrieb|dienst|system|modell|plan|zulagen?|bereitschaft|leiter(?:in)?)|(?:zwei|drei|vier|2|3|4|5|wechsel|nacht|früh|spät)-?\s?schicht(?:en|ig)?|(?:im|in) (?:\w+ )?schichten?"
        r"|shift (?:work|system|allowance|model|pattern|leader)|(?:two|three|night|rotating)[- ]shifts?|work(?:ing)? in shifts)\b", re.IGNORECASE),
    "laboratory": re.compile(rf"{_OWN}(?:(?:prüf|test|mess|entwicklungs|forschungs|qualitäts|analyse|chemie|werkstoff|elektronik|betriebs|dental|zahn)?-?labore?s?|laboratory|laboratories|labs?)\b|\b(?:in|im)\s+(?:\w+\s+)?eigenen\s+labor\b", re.IGNORECASE),
    "warehouse": re.compile(rf"{_OWN}(?:(?:hochregal|zentral|waren|ersatzteil|roh\w*|fertigwaren|auslieferungs|außen|tief\w*|kühl)?-?lager(?:halle\w*|haus|fläche\w*|standort\w*)?|logistikzentrum|warehouses?|distribution cent(?:er|re)s?|logistics cent(?:er|re))\b", re.IGNORECASE),
    "production": re.compile(
        rf"{_OWN}(?:\w*produktion(?:sst[aä]tten?|sst[aä]ndort\w*|shallen?|sfl[aä]che|sanlagen)?|\w*fertigung|(?:haupt|stamm|zweig|beton|guss|press|walz|druck|säge)?werke?n?|\w*werkstatt|production(?! process| partner)(?: facility| facilities| site\w*| plant\w*)?|manufacturing(?: site\w*| plant\w*| facilit\w*)?|factory|factories|plants?|workshop)\b"
        r"|\b(?:wir|we)\s+(?:\w+\s+){0,3}?(?:produzieren|fertigen|stellen\b[^.]{0,60}\bher|manufacture|produce)\b|\b(?:produziert|gefertigt|hergestellt)\s+(?:wird|werden)?\s*(?:\w+\s+){0,3}?(?:bei uns|in unserem)\b", re.IGNORECASE),
    "fully_remote": re.compile(
        r"\b(?:fully remote|remote[- ]only|remote[- ]first|100 ?% remote|vollständig remote|komplett remote|rein remote|ohne (?:festes )?büro|no (?:physical )?office)\b", re.IGNORECASE),
    "office_first": re.compile(
        r"\b(?:office[- ]first|präsenzkultur|(?:mindestens|at least|\w+)\s+(?:\w+\s+)?(?:tage?|days?)\s+(?:pro woche\s+|a week\s+|per week\s+|die woche\s+|in der woche\s+)?(?:im büro|vor ort|in präsenz|in the office|on[- ]site)|überwiegend (?:im büro|vor ort)|arbeiten (?:wir )?(?:hauptsächlich |grundsätzlich |meist )?(?:im büro|vor ort|in präsenz))\b", re.IGNORECASE),
}
_MAY = re.compile(r"\b(?:möglich\w*|optional|oder|nach absprache|wahlweise|können|kannst|bis zu|possible|or|up to|may|can|wenn|if)\b", re.IGNORECASE)
_SOLD_TO_PRODUCERS = re.compile(
    r"\b(?:für|for|in|of)\s+(?:ihre[rnms]?|your|kundeneigene\w*)\b|\bIhre[rnms]?\s+(?:Produktion|Fertigung|Lager|Labor|Werk|Schicht\w*)|\bunsere[rnms]?\s+(?:\w+\s+)?(?:kunden|partner|lieferanten|zulieferer)\b|\bour\s+(?:\w+\s+)?(?:customers|clients|partners|suppliers)\b"
    r"|\b(?:software|app|planer|planung|personaleinsatzplanung|verwaltung)\b[^.]{0,40}schicht|\bschichtplan(?:ung|er)?s?-?software", re.IGNORECASE)


# Production, a store or a laboratory the company no longer has, or a figure of speech.
_WORK_ENDED = re.compile(
    r"\b(?:eingestellt|verkauft|aufgelöst|aufgegeben|stillgelegt|geschlossen|ausgelagert|verlagert|abgegeben|outsourced|sold|closed|discontinued|relocated)\b", re.IGNORECASE)
_NO_WORKPLACE = re.compile(
    r"\b(?:podcasts?|videos?|filme?|content|inhalte\w*|ideen|ideas|webinar\w*|seminar\w*|schulung\w*|workshops?|training\w*|kurse?|kontakte?|verbindung\w*|zusammenhang|hosted|gehostet|gutachten|pläne|zeichnungen|konzepte|expertisen|lohnfertig\w*|auftragsfertig\w*|subunternehm\w*|contract manufactur\w*|betrieben von|operated by|run by)\b", re.IGNORECASE)
_SHIFTS_OF_OTHERS = re.compile(r"\b(?:software|app|tool|lösung\w*|solutions?|planen|plant|entwickeln|helps?|hilft|unterstütz\w*|beraten|berät)\b", re.IGNORECASE)


def work_types(sentence: str) -> list[tuple[str, int, int]]:
    if len(sentence) > MAX_SENTENCE:
        return []
    return [(kind, m.start(), m.end()) for kind, pattern in _WORK.items() if (m := pattern.search(sentence))]


def check_work_type(document: SourceDocument, span: tuple[int, int], kind: str, company: CompanyContext) -> Problem | None:
    """A statement on how the company itself works. A single vacancy never makes the whole company remote."""
    s, e = document.source.sentence(*span)
    sentence = document.source.flat[s:e]
    hit = next((x for x in work_types(sentence) if x[0] == kind), None)
    if hit is None:
        return "meaning", "the sentence does not state this way of working"
    if NEGATED.search(sentence) and kind != "fully_remote" or re.search(r"\b(?:kein\w*|no|not|nicht)\s+(?:\w+\s+)?(?:schicht|shift|remote)", sentence, re.IGNORECASE):
        return "meaning", "the sentence contains a negation"
    if _WORK_ENDED.search(sentence):
        return "time", "the text says that this has ended"
    if _NO_WORKPLACE.search(sentence):
        return "meaning", "the words are used for something else than a place of work"
    if _SOLD_TO_PRODUCERS.search(sentence) or kind == "shifts" and _SHIFTS_OF_OTHERS.search(sentence):
        return "entity", "it is about customers or suppliers, not about the company's own work"
    if re.search(r"\b(?:ehemalig\w*|früher\w*|damals|anfangsjahr\w*|bis (?:19|20)\d\d|geplant\w*|künftig\w*|former\w*|used to|planned|will be)\b", sentence, re.IGNORECASE):
        return "time", "the text does not describe the current situation"
    if kind in ("fully_remote", "office_first"):
        if document.kind == "job" and kind == "fully_remote":
            return "scope", "one vacancy does not describe the whole company"
        if _MAY.search(sentence):
            return "meaning", "it is an option, not the rule"
        if not (document.own_voice and OWN_VOICE.search(sentence) or _without_name(sentence, company) != sentence):
            return "scope", "the sentence does not speak of the whole company"
    owner = owner_problem(document, s + hit[1], s + hit[2], company)
    return ("entity", owner) if owner else None


# ------------------------------------------------------------------ list of sites
_ONLY_SITE = re.compile(
    r"\b(?:unser(?:em)?|our)\s+(?:einzige[nr]?|only|single|sole)\s+(?:standort|büro|niederlassung|location|office|site)\b(?=\W*$|[.;:!)]|\s+(?:ist|befindet|liegt|bleibt|is|lies|remains)\b)|\b(?:nur|ausschließlich|only)\s+(?:an\s+|at\s+)?(?:einem|einen|one|a single)\s+(?:\w+\s+)?(?:standort|location|site|office)\b"
    r"|\balle\w*\s+(?:mitarbeit\w*|kolleg\w*|abteilungen)?\s*(?:(?:arbeiten|sitzen|sind)\s+)?(?:an|unter)\s+einem\s+(?:standort|dach)\b|\b(?:everyone|all employees|whole team)\b[^.]{0,30}\b(?:one|a single) (?:site|location|roof|office)\b", re.IGNORECASE)
_ALL_AT_ONE = re.compile(r"^\W*(?:alle|everyone|all)\s+(?:an|at)\s+(?:einem|one|a single)\s+(?:standort|site|location)\W*$", re.IGNORECASE)
_WE_ARE = re.compile(r"\b(?:wir sind|wir beschäftigen|unser team|we are|we have|our team)\b", re.IGNORECASE)
# "Nur an einem Standort bieten wir diese Schulung an": a service, not where the company is.
_ONLY_ONE = re.compile(r"\b(?:nur|ausschließlich|only|alle\w*)\b", re.IGNORECASE)
_IS_THERE = re.compile(r"\b(?:arbeit\w*|sitzen|vertreten|tätig|ansässig|haben (?:wir )?(?:nur|ausschließlich)|wir haben|we have|work\w*|operate|based|located|(?:wir|we|alle\w* (?:mitarbeit\w*|kolleg\w*)) (?:sind|are)|everyone|all employees|whole team)\b", re.IGNORECASE)
_HAS_SITES = re.compile(
    r"\b(?:haben|hat|besitzen|betreib\w*|unterhalten|unterhält|verfügen über|verfügt über|(?:sind|arbeiten|vertreten|tätig|wir) an|sind mit|ist mit|unsere[nr]?|an unseren|auf|have|has|operates?|run|maintains?|our|work (?:at|from)|based (?:at|in)|across|with)\s+(?:\w+\s+)?$"
    r"|^\W*(?:mit\s+|an\s+)?$", re.IGNORECASE)
# A list that is open, or sites that are looked after, rebuilt or added.
_NOT_ALL_SITES = re.compile(
    r"\b(?:unter anderem|u\. ?a\.|z\. ?b\.|beispielsweise|etwa|among others|including|such as|for example|weitere\w*|zusätzlich\w*|neue[nrsm]?|new|additional|betreu\w*|such(?:en|t)|modernisier\w*|renovier\w*|saniert?|eröffn\w*|open(?:s|ed|ing)|look(?:s|ing)? for|hiring)\b", re.IGNORECASE)
# People who belong to the company but do not work at its site.
_FIELD_STAFF = re.compile(
    r"\b(?:\w*außendienst\w*|field (?:service|sales|staff|engineers?)|(?:fully |100 ?% )?remote(?:[- ](?:team|first|only|staff|employees|work\w*|mitarbeit\w*|kolleg\w*))?)\b", re.IGNORECASE)
_NUMBERS = {"zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_COUNTED_SITES = re.compile(
    rf"\b(?P<n>\d{{1,2}}|{'|'.join(_NUMBERS)})\s+(?:\w+\s+)?(?:standorten?|niederlassungen|büros|filialen|werken?|locations|offices|sites)\b(?P<between>[^.;]{{0,25}}?)(?:\s+in\s+|:\s*|\s*\(|\s+[–-]\s+)(?P<towns>[A-ZÄÖÜ][^.;)]{{2,160}})", re.IGNORECASE)
_TOWN_LIST = re.compile(r"[A-ZÄÖÜ][\wäöüß.\-]+(?:\s(?:am|an der|ob der|bei|im|b\.)\s[A-ZÄÖÜ][\wäöüß.]+|\s[A-ZÄÖÜ][\wäöüß\-]+)?")
_COUNTRY = re.compile(r"deutschland|germany|österreich|austria|schweiz|switzerland|europa|europe|bayern|usa|welt|ländern|countries|region", re.IGNORECASE)


def site_list(sentence: str) -> tuple[str, tuple[str, ...], int, int] | None:
    """("single_site", (), ...) or ("all_sites", towns, ...), only where the wording makes the list complete."""
    if len(sentence) > MAX_SENTENCE:
        return None
    only = _ONLY_SITE.search(sentence)
    if only:
        return "single_site", (), only.start(), only.end()
    for m in _COUNTED_SITES.finditer(sentence):
        number = int(m["n"]) if m["n"].isdigit() else _NUMBERS[m["n"].lower()]
        names = re.split(r"\s*,\s*|\s+(?:und|sowie|and|&)\s+", m["towns"])
        towns = []
        for name in names:
            town = _TOWN_LIST.match(name)
            if not town:
                break
            towns.append(town.group())
            if len(town.group()) < len(name.strip()):  # the enumeration ends inside this part
                break
        if number == len(towns) and number > 1 and not any(_COUNTRY.search(t) for t in towns):
            return "all_sites", tuple(towns), m.start(), m.start("towns") + len(m["towns"])
    return None


def check_site_list(document: SourceDocument, span: tuple[int, int], company: CompanyContext) -> tuple[Problem | None, str | None, tuple[str, ...]]:
    s, e = document.source.sentence(*span)
    sentence = document.source.flat[s:e]
    found = site_list(sentence)
    if found is None:
        return ("meaning", "the wording does not make the list of sites complete"), None, ()
    kind, towns, start, end = found
    others = re.search(r"\b(?:händler\w*|partner\w*|kunden\w*|vertretung\w*|dealers?|distributors?|customers?|messe\w*|gruppe|group|konzern)\b", sentence, re.IGNORECASE)
    if others:
        return ("entity", f"it may be about others (\"{others.group()}\")"), kind, towns
    if NEGATED.search(sentence) or re.search(r"\b(?:geplant\w*|künftig\w*|bald|früher\w*|ehemalig\w*|damals|planned|former\w*|soon|waren|were|geschlossen|closed)\b", sentence, re.IGNORECASE) or _WORKED_THERE.search(sentence):
        return ("time", "the text does not describe the current sites"), kind, towns
    if kind == "all_sites" and _NOT_ALL_SITES.search(sentence):
        return ("meaning", "the list is open, or the sentence is about something done at these sites"), kind, towns
    if kind == "single_site" and not re.match(r"\W*$|[.,;:!)]|\s+(?:ist|befindet|liegt|bleibt|is|lies|remains|vertreten|tätig|ansässig|arbeite\w*|zu\w*|in|und|and)\b", sentence[end:], re.IGNORECASE):
        return ("meaning", "the sentence narrows what is done at one site"), kind, towns
    if kind == "all_sites" and not _HAS_SITES.search(sentence[:start]):
        return ("meaning", "the sentence does not say that these are the company's sites"), kind, towns
    if kind == "single_site" and _ONLY_ONE.match(sentence, start) and not (_IS_THERE.search(sentence) or _ALL_AT_ONE.match(sentence)):
        return ("meaning", "the sentence does not say that the company has one site only"), kind, towns
    # "Wir sind ein Team von 22 Mitarbeitern. Alle an einem Standort."
    continues = _ALL_AT_ONE.match(sentence) and _WE_ARE.search(document.source.flat[slice(*document.source.sentence(max(0, s - 2), max(0, s - 1)))])
    if not (document.own_voice and (continues or OWN_VOICE.search(sentence)) or _without_name(sentence, company) != sentence):
        return ("entity", "the sentence does not say whose sites they are"), kind, towns
    owner = owner_problem(document, s + start, s + end, company)
    return (("entity", owner) if owner else None), kind, towns


def field_staff(documents: Iterable[SourceDocument]) -> str | None:
    """The first words on the company's own pages that speak of people who work elsewhere."""
    return next((hit.group() for d in documents if d.own_voice and (hit := _FIELD_STAFF.search(d.source.flat))), None)


# ------------------------------------------------------------------ state of the company
_STATES = {
    "insolvent": re.compile(
        r"\b(?:insolvenzantrag\w*|insolvenzverfahren|insolvenz angemeldet|(?:hat|haben|musste) insolvenz|zahlungsunfähig\w*|ist insolvent|filed for (?:insolvency|bankruptcy)|insolvency proceedings|is insolvent|in liquidation|i\. ?l\.)", re.IGNORECASE),
    "closed": re.compile(
        r"\b(?:geschäftsbetrieb|geschäftstätigkeit|betrieb|operations?|trading)\b(?!\s+(?:de[rs]|unsere[rs]|eine[rs]|von|of|at|in|on)\b)[^.]{0,40}?\b(?:eingestellt|aufgegeben|ceased|discontinued)\b"
        r"|\b(?:ceased|discontinued)\s+(?:all\s+)?(?:trading|operations|business)\b"
        r"|\b(?:unternehmen|firma|gesellschaft|betrieb|business|company|gmbh|ag|kg)\b[^.,]{0,40}?\b(?:aufgelöst|aufgegeben|dauerhaft geschlossen|für immer geschlossen|closed down|permanently closed|dissolved)\b"
        r"|\b(?:geben|gibt|stellen|stellt)\b[^.]{0,40}?\bgeschäftsbetrieb\b[^.]{0,30}?\b(?:auf|ein)\b|\bhave ceased (?:trading|operations)\b|\bdauerhaft geschlossen\b", re.IGNORECASE),
    "moved_away": re.compile(
        r"\b(?:unser\w*|our|den|the)\s+(?:(?-i:[a-zäöüß]+)\s+){0,2}(?:standort|niederlassung|büro|filiale|office|site|branch|location)\b(?:[^.]|(?<=\d)\.){0,60}?\b(?:geschlossen|aufgelöst|aufgegeben|closed|vacated)\b|\b(?:have|has) (?:\w+ )?(?:closed|vacated) our (?:\w+ )?(?:office|site|branch|location)\b|\b(?:schließen|schließt|closing|closes)\b[^.]{0,40}?\b(?:den |die |das |unser\w* |our |the )(?:\w+ )?(?:standort|niederlassung|büro|filiale|office|site|branch)\b", re.IGNORECASE),
}
_NO_STATE = re.compile(
    r"\b(?:kanzlei|rechtsanw\w*|insolvenzverwalter\w*|insolvenzrecht\w*|mandant\w*|kunden?|schuldner\w*|gläubiger\w*|beratung|beraten|law firm|clients?|customers?|lawyers?|insolvenzgeld|feiertag\w*|urlaub\w*|weihnacht\w*|betriebsferien|vorübergehend|temporar\w*|holiday\w*"
    r"|corona\w*|pandemi\w*|aufgehoben|abgeschlossen|beendet|überstanden|terminated|widerruf|im falle|für den fall|wenn|sofern|if|in the event|kündig\w*|agb|konkurrent\w*|wettbewerber|competitor)\b", re.IGNORECASE)
# "Unser Büro ist am Freitag geschlossen", "Unsere Filiale schließt um 18 Uhr", "our building site": opening hours and others.
_OPENING_HOURS = re.compile(
    r"\b(?:(?:mon|diens|donners|frei|sams|sonn)tags?|mittwochs?|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|wochenend\w*|weekends?|ostern|easter|pfingsten|silvester|neujahr|brückentag\w*|mittags|öffnungszeiten|opening hours|uhr|\d\s?[ap]m"
    r"|besucher\w*|visitors?|publikumsverkehr|public|building sites?|baustelle\w*|umbau\w*|website|webseite|online-?shop|vortrag|seminar|webinar)\b", re.IGNORECASE)
_CLOSED_FOR_GOOD = re.compile(r"\b(?:haben|hat|wurden?|worden|have|has|was|were|been|dauerhaft|endgültig|permanently|schließen|schließt|closing|closes|vacated)\b", re.IGNORECASE)
# Whose event it is. "Unser Lieferant" contains "unser" and is somebody else.
_THE_COMPANY = re.compile(
    r"\b(?:wir|we)\b|\b(?:unser\w*|our)\s+(?:unternehmen\w*|firma|gesellschaft|betrieb\w*|geschäftsbetrieb\w*|geschäftstätigkeit|company|business|firm|operations?|trading|standort\w*|niederlassung\w*|büros?|filialen?|(?:\w+\s)?(?:office|site|branch|location))\b", re.IGNORECASE)
_COMPANY_IS = re.compile(
    r"(?:\b(?:wir|we)\b|\b(?:unser\w*|our)\s+(?:unternehmen|firma|gesellschaft|betrieb|company|business|firm)|§)\W+(?:(?:gmbh|ag|kg|se|ohg|ug|co|mbh|&)\W+)*(?:hat|haben|mussten?|ist|sind|has|have|had|is|are)\b[^,;.]{0,60}?(?:insolven|zahlungsunfähig|liquidation|bankruptcy)"
    r"|(?:vermögen|insolvenzverfahren)\s+(?:\w+\s+){0,3}?§|(?:insolvenz|insolvency)\w*\s+(?:der|von|of)\s+§|§[^,;.]{0,25}\bi\. ?l\.", re.IGNORECASE)
_FOR_A_WHILE = re.compile(r"\b(?:wegen|während|zwischen|dauer|renov\w*|inventur|sanierung|umzugs|during|due to|for (?:renovation|maintenance|the)|until|bis)\b", re.IGNORECASE)
_FOR_GOOD = re.compile(r"\b(?:dauerhaft|endgültig|permanently|aufgelöst|aufgegeben|vacated)\b", re.IGNORECASE)
_NAMED_SITE = re.compile(r"\b(?i:standort|niederlassung|büro|filiale|office|site|branch|location)\s+(?:in\s+)?[A-ZÄÖÜ][a-zäöüß]{2,}")
_TAKEN_OVER = re.compile(r"\b(?:übernommen|übernahme|erworben|acquired|took over|takeover|deren|dessen|whose|insolvente[nrms]?)\b", re.IGNORECASE)
_LEGAL_PAGE = re.compile(r"datenschutz|privacy|agb|terms|nutzungsbedingungen", re.IGNORECASE)


def _marked(sentence: str, company: CompanyContext) -> str:
    """The sentence with every mention of the company's name replaced by "§"."""
    names = {n for full in (company.legal_name, company.name) if full for n in (full, re.sub(r"\s+(?:GmbH|gGmbH|mbH|AG|SE|KGaA|KG|OHG|UG|eG)\b.*$", "", full)) if len(n) >= 3}
    return re.sub("|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)), "§", sentence, flags=re.IGNORECASE) if names else sentence


def company_state(sentence: str) -> tuple[str, int, int] | None:
    if len(sentence) > MAX_SENTENCE:
        return None
    return next(((kind, m.start(), m.end()) for kind, pattern in _STATES.items() if (m := pattern.search(sentence))), None)


def check_company_state(document: SourceDocument, span: tuple[int, int], company: CompanyContext) -> tuple[Problem | None, str | None]:
    s, e = document.source.sentence(*span)
    sentence = document.source.flat[s:e]
    found = company_state(sentence)
    if found is None:
        return ("meaning", "the sentence does not state such an event"), None
    kind, start, end = found
    if NEGATED.search(sentence) or _NO_STATE.search(sentence) or _LEGAL_PAGE.search(document.url):
        return ("meaning", "it is about others, a possibility, a holiday or something that has ended"), kind
    if _OPENING_HOURS.search(sentence) or kind == "moved_away" and not _CLOSED_FOR_GOOD.search(sentence):
        return ("meaning", "it is about opening hours or something else that is closed, not about giving up a site"), kind
    if _TAKEN_OVER.search(sentence):
        return ("entity", "it is about a company that was taken over"), kind
    if kind == "moved_away" and not _FOR_GOOD.search(sentence) and (_FOR_A_WHILE.search(sentence) or not (_NAMED_SITE.search(sentence) or dates_in(sentence))):
        return ("meaning", "the sentence does not say that the site was given up for good"), kind
    if kind == "insolvent" and not _COMPANY_IS.search(_marked(sentence, company)):
        return ("entity", "the sentence does not say that the company itself is insolvent"), kind
    named = _without_name(sentence, company) != sentence
    if not (named or document.own_voice and _THE_COMPANY.search(sentence)):
        return ("entity", "the sentence does not name the company"), kind
    if any(_without_name(o[2], company) == o[2] for o in organisations(sentence, company)):
        return ("entity", "the sentence names another organisation"), kind
    reason = client_problem(document, s + start, s + end) or owner_problem(document, s + start, s + end, company)
    return (("entity", reason) if reason else None), kind
