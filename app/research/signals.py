"""Buying signals: what happened or is planned, whether it is this company's step, and when.

The type comes from the wording and not from the method that proposed it. "Planned" is never reported as "completed": if
neither the wording nor a date ahead settles it, the claim is rejected as ambiguous. A dated headline in the present tense
("Muster opens a new plant") is "reported": the date is that of the report, and whether it is done stays open.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.discovery.normalize import tokens
from app.research.attribution import _GROUP_CUE, OWN_VOICE, _group_website, _site_is_own, _words, is_own_mention, organisations
from app.research.claims import CompanyContext
from app.research.dates import TextDate, dates_in, first_day, last_day
from app.research.documents import SourceDocument
from app.research.frames import _FOR_OTHERS, about_the_company, _without_name
from app.research.text import SourceText

Problem = tuple[str, str]

PLANNED, COMPLETED, IN_PROGRESS, IN_FORCE, REPORTED = "planned", "completed", "in_progress", "in_force", "reported"
NEW_SITE, RELOCATION, EXPANSION, RETURN, GROWTH = "new_site", "relocation", "expansion", "return_to_office", "headcount_growth"
FUNDING, WORKPLACE, BENEFITS, VACANCY = "funding", "workplace_change", "benefits_initiative", "relevant_vacancy"
TYPES = (NEW_SITE, RELOCATION, EXPANSION, RETURN, GROWTH, FUNDING, WORKPLACE, BENEFITS, VACANCY)
_ALLOWED = {
    NEW_SITE: {PLANNED, COMPLETED, REPORTED}, RELOCATION: {PLANNED, COMPLETED, REPORTED}, EXPANSION: {PLANNED, COMPLETED, REPORTED}, RETURN: {PLANNED, IN_FORCE, REPORTED},
    GROWTH: {IN_PROGRESS, COMPLETED, PLANNED, REPORTED}, FUNDING: {COMPLETED}, WORKPLACE: {PLANNED, COMPLETED, REPORTED}, BENEFITS: {PLANNED, COMPLETED, REPORTED},
}
MAX_AGE_YEARS = 2
MAX_SENTENCE = 1_500  # longer text without an end of a sentence is no statement

_PLACE = (
    r"(?:\w*(?:standort|niederlassung|gebäude|firmensitz|hauptsitz|zentrale|halle|produktionsstätte|filiale|logistikzentrum|campus|büro|räumlichkeiten|geschäftsstelle|anlage|fabrik|store|showroom)(?:e?s|en|e|n|er|ern)?|(?<!\w)(?:haupt|stamm|zweig|beton|transportbeton|guss|press|walz|druck|säge)?werk(?:e?s|en|e|n)?|büros|büroräume\w*"
    r"|offices?|sites?|plants?|laborator(?:y|ies)|facilit(?:y|ies)|locations?|buildings?|warehouses?|headquarters|factory|premises|stores?|branch(?:es)?|distribution cent(?:er|re))(?!\w|-[a-z]|\s+(?:builder|search|map)\b)")
_NEW = r"(?:neue[nrsm]?|zweite[nrsm]?|dritte[nrsm]?|weitere[nrsm]?|zusätzliche[nrsm]?|new|second|third|another|additional)"
_OPEN = (r"(?:eröffn\w*|eingeweiht|einweih\w*|bezieh\w*|bezog\w*|gebaut|bauen|baut|entsteh\w*|errichte\w*|fertiggestellt|fertigstellung|spatenstich|grundstein\w*|richtfest|in betrieb"
         r"|open(?:s|ed|ing)?|inaugurat\w*|buil(?:t|ds?|ding)|construct\w*|complet\w*|launch\w*|set(?:s|ting)? up)\b")
_BUILDING_STEP = r"\b(?:neubau(?:s|ten)?|spatenstich|grundsteinlegung|richtfest|einweihung|eröffnung|groundbreaking|grand opening)\b"
_CANTEEN = r"(?:\w*kantine\w*|\w*(?:betriebs|mitarbeiter|personal)restaurant\w*|betriebsgastronomie|canteens?|cafeterias?|staff restaurant|\w*(?:mittags|gemeinschafts|betriebs)verpflegung|mittagessen|\w*caterer|catering|lunch (?:offer|service))"

# Taking over another business. "Wir übernehmen die Planung für Unternehmen" is a service, "übernimmt die Leitung" a person.
_BUSINESS = r"(?:(?:mehrheits)?anteile|mehrheit|geschäft(?:s|e|sbereich\w*)?|[\w\-]+-geschäft|unternehmen|firma|betrieb|hersteller\w*|spezialist\w*|anbieter\w*|gmbh|ag|se|kg|ltd|inc|llc|majority|stake|shares|business|company|manufacturer|provider|specialist)"
_NO_DUTY = r"(?:(?!\b(?:für|for|verantwortung|aufgaben?|kosten|haftung|leitung|führung|geschäftsführung|vorsitz|planung|montage|patenschaft\w*|auszubildende\w*|azubis?|responsibility|costs?|role)\b)[^.])"
_TAKEOVER = (
    rf"\b(?:übernimmt|übernehmen|erwirbt|erwerben|kauft|acquires?|buys|takes? over|acquired|took over)\b{_NO_DUTY}{{0,110}}?\b{_BUSINESS}\b",
    rf"\b{_BUSINESS}\b{_NO_DUTY}{{0,90}}?\b(?:übernommen|erworben|gekauft)\b",
    r"\bübernahme\b[^.]{0,90}?\b(?:abgeschlossen|vollzogen)\b")
_BENEFIT = (r"(?:benefits?|\w*jobrad|dienstrad\w*|bike-?leasing|deutschlandticket\w*|jobticket\w*|wellpass|urban sports\w*|egym\w*|\w*zuschuss|\w*zuschüsse|\w*gutschein\w*|sachbezug\w*|vier-tage-woche|4-tage-woche|four-day (?:work ?)?week|4-day (?:work ?)?week"
            r"|homeoffice\w*|home office|gesundheitsprogramm|altersvorsorge|altersversorgung|\w*urlaubstage?|betriebskita|kinderbetreuung|sabbatical|workation\w*|meals?|lunch|allowance|pension (?:plan|scheme)|health insurance|gym membership|childcare|parental leave|days of (?:leave|vacation)|wellbeing program\w*)")

_CUES: dict[str, tuple[re.Pattern[str], ...]] = {k: tuple(re.compile(p, re.IGNORECASE) for p in v) for k, v in {
    WORKPLACE: (
        rf"{_CANTEEN}[^.]{{0,80}}?\b(?:geschlossen|schließ\w*|schloss|renovier\w*|saniert|umgebaut|umbau|moderni[sz]\w*|wiedereröffn\w*|übernimmt|übernommen|takes over|taken over|eröffn\w*|eingeweiht|abgelöst|ersetzt|wechsel\w*|gewechselt|clos(?:e[sd]?|ing)|renovat\w*|reopen\w*|open(?:s|ed)|replac\w*|switch\w*)\b",
        rf"\b(?:schließ\w*|schloss|renovier\w*|umbau\w*|moderni[sz]\w*|eröffn\w*|wechsel\w*|clos(?:e[sd]?|ing)|renovat\w*|open(?:s|ed)|replac\w*|switch\w*|introduc\w*|übernimmt|betreibt|takes over)\b[^.]{{0,60}}?{_CANTEEN}",
        r"\b(?:neue[nrsm]?|new)\s+(?:\w+\s+)?(?:kantinenpächter\w*|kantinenbetreiber\w*|cateringpartner\w*|pächter\w*\s+(?:der|unserer)\s+\w*kantine|canteen operator|catering partner)\b",
        # "eröffnet modernisierte Geschäftsstelle ... wieder": the site is not new, its rooms are.
        rf"\b(?:wiedereröffn\w*|reopen\w*|re-open\w*)\b[^.]{{0,80}}?{_PLACE}", rf"{_PLACE}[^.]{{0,80}}?\b(?:wiedereröffn\w*|reopen\w*|re-open\w*|(?:eröffnet|öffnet)\s+wieder|wieder\s+(?:eröffnet|geöffnet))\b",
        rf"\b(?:eröffnet|öffnet)\b[^.]{{0,80}}?{_PLACE}[^.]{{0,60}}?\bwieder\b",
        rf"\b(?:renovier\w*|modernisier\w*|saniert|refurbish\w*|renovat\w*|redesign\w*)\b[^.]{{0,20}}?\b(?:unser\w*|our|its)\s+(?:\w+\s+)?(?:büros?|büroräume|verwaltungsgebäude|geschäftsstelle|offices?)\b",
        rf"\b(?:neue[nrsm]?|new)\s+(?:\w+\s+)?{_CANTEEN}",
        r"\b(?:neue[nrsm]?|new|moderne[nrsm]?)\s+(?:\w+\s+)?(?:arbeitswelt\w*|bürokonzept\w*|raumkonzept\w*|arbeitsplatzkonzept\w*|bürowelt\w*|workplace concept|office concept|working environment)\b",
        r"\b(?:büros?|bürogebäude|verwaltungsgebäude|offices?)\b[^.]{0,40}?\b(?:umgebaut|renoviert|modernisiert|saniert|renovated|refurbished|redesigned)\b"),
    RETURN: (
        r"\b(?:zurück|rückkehr|wieder|back|return\w*)\b[^.]{0,50}?\b(?:ins|im|in das|in die|in the|to the|to)\s+(?:\w+\s+)?(?:büro\w*|office|präsenz)\b",
        r"\b(?:ab|from|starting|künftig|zukünftig)\b[^.]{0,80}?\b(?:\w+\s+)?(?:tage?|days?)\b[^.]{0,30}?\b(?:büro|office|präsenz|vor ort|on[- ]site)\b",
        r"\b(?:mindestens|verpflichtend\w*|at least|a minimum of|mandatory|required)\b[^.]{0,30}?\b(?:tage?n?|days?)\b[^.]{0,40}?\b(?:im büro|in präsenz|vor ort|in the office|on[- ]site)\b",
        r"\b(?:präsenzpflicht|anwesenheitspflicht|bürotage|präsenztage|office mandate|return[- ]to[- ]office|mandatory office days)\b"),
    RELOCATION: (
        r"\bumzug\b", r"\bumgezogen\b", r"\bumziehen\b", r"\b(?:zieht|ziehen|zog|zogen)\b[^.]{0,80}?\bum\b(?!\s+(?:die|der|das|den|eine?n?|sie|ihn|\d))",
        rf"\b(?:zieht|ziehen|zog|zogen|gezogen)\b[^.]{{0,40}}?\b(?:in|an)\b[^.]{{0,40}}?\b{_NEW}\s+(?:\w+\s+)?{_PLACE}",
        r"\b(?:verleg\w*|verlager\w*)\b[^.]{0,50}?\b(?:sitz|firmensitz|hauptsitz|standort|zentrale|produktion|verwaltung)\b",
        # "Seit März finden Sie uns in neuen Büroräumen", "our new address since May"
        rf"\b(?:finden sie|findet ihr|find us|you(?:'ll| will| can)? find)\b[^.]{{0,110}}?\b(?:in|an|at)\s+(?:\w+\s+){{0,2}}?(?:neue[nmr]?|new)\b[^.]{{0,40}}?(?:{_PLACE}|\bräumen\b|\badresse\b|\baddress\b)",
        r"\b(?:neue (?:firmen)?(?:adresse|anschrift)|new (?:office |business )?address)\b",
        rf"\brelocat\w*\b|\bmov(?:e[sd]?|ing)\b[^.]{{0,40}}?\b(?:to|into)\b[^.]{{0,40}}?(?:{_PLACE}|{_NEW})"),
    NEW_SITE: (
        rf"\b{_NEW}\s+(?:[\w\-]+\s+){{0,3}}?{_PLACE}[^.]{{0,120}}?\b{_OPEN}", rf"\b{_OPEN}[^.]{{0,90}}?\b{_NEW}\s+(?:[\w\-]+\s+){{0,3}}?{_PLACE}",
        rf"{_BUILDING_STEP}", rf"\bam\s+neuen\s+(?:\w+\s+)?{_PLACE}", rf"\b(?:eröffn\w*|opened|opens|inaugurat\w*)\b[^.]{{0,60}}?{_PLACE}", rf"{_PLACE}[^.]{{0,60}}?\b(?:eröffnet|eingeweiht|opened|inaugurated)\b",
        rf"\b(?:begrüßen|welcome)\b[^.]{{0,80}}?\b(?:in|im|to|at)\s+(?:\w+\s+){{0,2}}?(?:neuen|new)\s+(?:\w+\s+){{0,2}}?(?:{_PLACE}|räumen\b)"),
    EXPANSION: (
        rf"\b(?:erweiter\w*|vergrößer\w*|ausbau\w*|ausgebaut|aufstock\w*|expand\w*|expansion|extend\w*|enlarg\w*)\b[^.]{{0,70}}?(?:{_PLACE}|\w*(?:produktionskapazität|produktionsfläche|bürofläche|lagerfläche|production capacity)\w*)",
        rf"(?:{_PLACE}|\w*(?:produktionskapazität|produktionsfläche|bürofläche|lagerfläche)\w*)[^.]{{0,70}}?\b(?:erweitert|erweitern|erweiterung|vergrößert|ausgebaut|expanded|expansion|extended)\b",
        r"\b(?:erweiterungsbau(?:s|ten)?|anbau(?:s|ten)?)\b(?! von)", rf"\binvesti\w*\b[^.]{{0,90}}?(?:million\w*|mio|€|euro)[^.]{{0,90}}?(?:{_PLACE}|produktion|production)",
        rf"\binvesti\w*\b[^.]{{0,50}}?(?:{_PLACE})[^.]{{0,60}}?(?:million\w*|mio|€|euro)", rf"(?:million\w*|mio|€|euro)\b[^.]{{0,40}}?{_PLACE}[^.]{{0,40}}?\binvestiert\b",
        *_TAKEOVER),
    FUNDING: (
        r"\b(?:finanzierungsrunde|wachstumsfinanzierung|kapitalerhöhung|serie[s]?[- ][a-e]\b|seed[- ](?:runde|round|funding)|funding round|venture capital|risikokapital|wagniskapital)",
        r"\b(?:strategische\w*|strategic|majority|mehrheitliche\w*)\s+(?:growth\s+)?(?:investition|investment|beteiligung|stake)\b",
        r"\b(?:raised|raises|secured|secures|sammelt\w*|eingesammelt|erhält|erhielt|erhalten)\b[^.]{0,40}?(?:€|\$|£|million\w*|mio)[^.]{0,60}?\b(?:investor\w*|funding|kapital|capital|finanzierung|series|runde|round)\b",
        r"\b(?:raises|raised|sammelt|closes|closed)\b[^.]{0,15}?[€$£]\s?\d", r"\b(?:closes|closed|schließt|abgeschlossen)\b[^.]{0,40}?\b(?:series [a-e]|investment round)\b"),
    GROWTH: (
        r"(?<!im )(?<!in the )(?<!in our )\b(?:team|belegschaft|mannschaft|workforce|headcount|personal|mitarbeiterzahl|mitarbeitendenzahl|zahl der (?:mitarbeit\w*|beschäftigt\w*)|number of employees)\b(?:\s+[^\s.,]+){0,5}?\s+(?:wächst|wachsen|gewachsen|wuchs|gestiegen|steigt|stieg|erhöht\w*|vergrößer\w*|verdoppelt\w*|aufgestockt|grow\w*|grew|increas\w*|doubl\w*|expand\w*)\b",
        r"\b(?:growing|wachsende[snmr]?|verstärk\w*|grow\w*|expand\w*|vergrößern)\s+(?:\w+\s+){0,2}?(?:team|belegschaft|workforce)\b",
        r"\b\d[\d.]*\s+(?:\w+\s+)?(?:neue[nr]?|zusätzliche[nr]?|weitere[nr]?|new|additional)\s+(?:\w+\s+)?(?:mitarbeit\w*|kolleg\w*|arbeitsplätze\w*|stellen|jobs|employees|colleagues|positions)\b",
        r"\b(?:neue|zusätzliche|weitere|new|additional)\s+(?:\w+\s+)?(?:arbeitsplätze|jobs)\b", r"\bauf\s+(?:\w+\s+){0,2}\d[\d.]*\s+(?:mitarbeit\w*|beschäftigt\w*)\s+(?:an)?gewachsen\b"),
    BENEFITS: (
        rf"\b(?:führ\w*|einführung|einzuführen|introduc\w*|launch\w*|roll\w* out)\b[^.]{{0,80}}?\b{_BENEFIT}\b", rf"\b{_BENEFIT}\b[^.]{{0,60}}?\b(?:eingeführt|introduced|rolled out)\b",
        # What starts on a day is new. "Wir bieten JobRad" is not.
        rf"\b(?:ab sofort|ab (?:dem )?(?:\d|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)|seit (?:dem )?(?:\d|januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)|from now on|starting (?:in )?\w+|as of \w+|since \w+)\b"
        rf"[^.]{{0,60}}?\b(?:bieten|bietet|erhalten|erhält|bekommen|profitieren|können|gibt es|offer|offers|receive|get|enjoy)\b[^.]{{0,90}}?\b{_BENEFIT}\b",
        r"\b(?:neue[rsn]?|new)\s+(?:mitarbeiter-?benefits?|benefits?(?: für| for|programm|-programm| program\w*)|employee benefits)\b"),
}.items()}

# IT projects, moves of customers and figures of speech use the same words.
_NOT_A_STEP = re.compile(
    r"\b(?:cloud|server\w*|daten\w*|software|plattform|website|webseite|homepage|domain|online-?shop|web-?shop|rechenzentrum|infrastruktur|sortiment|portfolio|produktpalette|horizont|perspektiv\w*|möglichkeit\w*"
    r"|ausstellung|messe|konto|kontoeröffnung|insolvenz\w*|umzugsunternehmen|umzugsservice|umzüge|migrat\w*|data ?cent(?:er|re)|platform|webinar|exhibition|trade (?:fair|show)|knowledge|wissen|wohnung\w*|wohnhäus\w*|wohnanlage\w*|apartments?|flats?|buch|book|studie)\b", re.IGNORECASE)
_TRADE = re.compile(r"\b(?:software|platform|data)[ -](?:company|provider|vendor|firm|house|specialist|unternehmen|anbieter|hersteller|spezialist)\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:kein(?:e[nrms]?)?|nicht|ohne|weder|abgesagt|gestoppt|no|not|without|cancel\w*|didn't|won't)\b", re.IGNORECASE)
_WISH = re.compile(r"\b(?:könnte\w*|würde\w*|hoffen|wünsch\w*|wenn|falls|prüfen|prüft|erwägt|denkbar|could|would|might|if|consider\w*|hope\w*)\b|\?\s*$", re.IGNORECASE)

_FUTURE = re.compile(
    r"\b(?:wird|werden|soll|sollen|will|wollen|planen|geplant\w*|planung|künftig\w*|zukünftig\w*|voraussichtlich\w*|demnächst|bald|in kürze|vor(?:haben|gesehen)|steht bevor|bevorstehend\w*|kommende[nrsm]?|freuen (?:wir )?uns auf|freut sich auf|look(?:s|ing)? forward to|entsteht|im bau|baubeginn|möchten"
    r"|plans? to|planning|planned|is set to|scheduled|upcoming|soon|under construction|to open|going to|will be|shall|intends?)\b", re.IGNORECASE)
_PLANT = re.compile(r"\bplant\b", re.IGNORECASE)  # "Mustertec plant ein Werk", but not "our plant"
_ENGLISH = re.compile(r"\b(?:the|our|we|and|of|has|its|with|for)\b", re.IGNORECASE)
_DONE = re.compile(
    r"\b(?:wurden?|worden|haben|hat|hatten?|sind|ist|war(?:en)?|has|have|had|was|were|been)\b[^.;]{0,200}?\b(?:eröffnet|eingeweiht|bezogen|umgezogen|gezogen|gebaut|errichtet|erweitert|vergrößert|ausgebaut|fertiggestellt|abgeschlossen|verlegt|verlagert"
    r"|gewachsen|gestiegen|erhöht|verdoppelt|geschaffen|aufgestockt|investiert|erhalten|eingesammelt|renoviert|saniert|umgebaut|modernisiert|geschlossen|abgelöst|ersetzt|gewechselt|eingeführt|gestartet|eingestellt|begrüßt|übernommen|erworben|gekauft|wiedereröffnet"
    r"|acquired|taken over|reopened|opened|moved|relocated|built|completed|expanded|extended|grown|increased|doubled|raised|secured|received|renovated|refurbished|redesigned|closed|replaced|switched|introduced|launched|inaugurated|invested|created|hired)\b"
    r"|\b(?:eröffnete[nt]?|bezog(?:en)?|zog(?:en)?|weihte[nt]?|erweiterte[nt]?|vergrößerte[nt]?|investierte[nt]?|wuchs(?:en)?|stieg(?:en)?|erhielt(?:en)?|sammelte[nt]?|schloss(?:en)?|renovierte[nt]?|verlegte[nt]?|führte[nt]?|schuf(?:en)?|baute[nt]?|stellte[nt]?"
    r"|opened|moved|relocated|expanded|grew|increased|doubled|raised|secured|received|renovated|closed|replaced|switched|introduced|launched|inaugurated|invested|created|hired|acquired|took over|reopened|closes|raises)\b"
    r"|\bab sofort\b|\bfrom now on\b|\b(?:nun|jetzt|now)\s+(?:am|in|at)\b|\bnach (?:dem|unserem) umzug\b|\bist geschafft\b|\b(?:strategic|strategische) (?:investment|investition) (?:by|durch|von)\b", re.IGNORECASE)
# The present tense of a report. German uses the same form for the participle ("Neue Filiale eröffnet").
_PRESENT = re.compile(
    r"\b(?:eröffne[nt]|öffnet|bezieh(?:t|en)|zieh(?:t|en)|verleg(?:t|en)|verlager(?:t|n)|erweiter(?:t|n)|vergrößer(?:t|n)|investier(?:t|en)|bau(?:t|en)|errichte[nt]|schaff(?:t|en)|nimmt|nehmen|übernimmt|übernehmen|erwirbt|kauft|modernisier(?:t|en)|renovier(?:t|en)"
    r"|schließt|wechselt|führ(?:t|en)|wächst|biete[nt]|betreibt|stellt|kehr(?:t|en)|holt|opens?|moves?|relocates?|expands?|builds?|extends?|invests?|creates?|launches|acquires?|takes over|buys|introduces?|renovates?|reopens?|inaugurates?|offers?|brings?|returns?)\b", re.IGNORECASE)
# "2025: Fertigstellung des Anbaus" in a list of milestones.
_FINISHED = re.compile(r"\b(?:fertigstellung|abschluss|eröffnung|einweihung|inbetriebnahme|umzug|bezug|einzug|completion|opening|inauguration|relocation)\b", re.IGNORECASE)
_ROOMS = re.compile(rf"{_PLACE}|\b(?:\w*räum(?:e|en|lichkeiten)|\w*raum(?:e?s)?|\w*neubau\w*|\w*anbau\w*|umzug|relocation)\b", re.IGNORECASE)
_SINCE = re.compile(r"\b(?:seit|since)\b", re.IGNORECASE)
_ONGOING = re.compile(r"\b(?:wächst|wachsen|wachsende[snmr]?|growing|steigt|verstärken|vergrößern|is expanding|are expanding|stetig|kontinuierlich|weiter)\b", re.IGNORECASE)
_IN_FORCE = re.compile(r"\b(?:gilt|gelten|seit|arbeiten wieder|sind wieder|müssen wieder|kehrten|zurückgekehrt|ab sofort|mindestens|verpflichtend\w*|at least|a minimum of|mandatory|required|has returned|have returned|are back|since|applies|wurde eingeführt)\b", re.IGNORECASE)
# "Seven years later the first branch was opened" tells the history of the company.
_HISTORY = re.compile(r"\b(?:jahre? (?:später|darauf|danach)|years? later|damals|einst|in den \S+ jahren|in the \S+s\b|jubiläum\w*|anniversary|gründungsjahr)", re.IGNORECASE)
# "Ob Neubau, Sanierung oder Umnutzung", "NEUBAU planen": a line of business. A building of its own has an article, an
# owner or a place.
_ONE_BUILDING = re.compile(r"\b(?:de[rsmn]|das|dies\w*|eine?[snmr]?|unser\w*|ihr\w*|am|im|zum|beim|vom)\s+(?:[\w\-]+\s+){0,2}$", re.IGNORECASE)
# "Den Neubau der Grundschule", "our competitor opened": a building or a step of somebody else.
_BUILT_FOR = re.compile(rf"\s+(?:de[rs]|eine[rs]|of (?:the|a))\s+(?:[\w\-]+\s+){{0,2}}?(?!{_PLACE})(?-i:[A-ZÄÖÜ])[\w\-]+", re.IGNORECASE)
_CLIENTS = re.compile(r"\b(?:ein|eine[srnm]|unser|unsere[srnm]|des|the|a|our)\s+(?:\w+\s+)?(?:kunden?|auftraggebers?|bauherr\w*|mandanten|customer(?:'s)?|client(?:'s)?)\b", re.IGNORECASE)
# "... eines neuen Werks, das unser Lieferant eröffnet hat"
_THEIR_STEP = re.compile(r",\s*(?:das|die|der|den|which|that)\s+(?:unser\w*|our)\s+(?:\w+\s+)?(?:lieferant\w*|zulieferer\w*|partner\w*|kunde\w*|wettbewerber\w*|supplier\w*|customer\w*|competitor\w*)\b", re.IGNORECASE)
_CUSTOMERS_FIRST = re.compile(r"\W*(?:\w+\s+)?(?:kunden|mandanten|gäste|partner|lieferanten|mieter|customers|clients|guests|suppliers|tenants)\b", re.IGNORECASE)
_OTHER_ACTOR = re.compile(
    r"\b(?:unser\w*|our)\s+(?:\w+\s+)?(?:wettbewerber|mitbewerber|konkurrent|lieferant|zulieferer|nachbar|vermieter|mieter|tenant|partner|azubi|auszubildende[rn]?|praktikant|kolleg(?:e|in)|mitarbeiter(?:in)?|competitor|supplier|neighbou?r|landlord|partner|apprentice|colleague|employee)\b", re.IGNORECASE)
# "Eatery (Eröffnung geplant für 02.2026)" in a list of the neighbourhood, "Neue Technologien im Neubau- und
# Instandhaltungsbereich": a bare word without the company as its owner.
_COMPOUND = re.compile(r"-\s+(?:und|and|oder|or)\b|-?(?:bereich|gebiet|projekte?n?)\b", re.IGNORECASE)
# "Ab dem 7. Januar sind wir wieder im Büro für Sie da": back from the holidays, or from parental leave.
_BACK_FROM = re.compile(r"\b(?:für sie da|erreichbar|urlaub\w*|weihnacht\w*|feiertag\w*|\w*ferien|jahreswechsel|neujahr|holidays?|christmas|vacation|new year|elternzeit|parental leave|messe\w*|beim kunden|bei kunden|kundentermin\w*|client site)\b", re.IGNORECASE)
_TAKEN_OVER = re.compile(r"\b(?:wird|wurde|werden|wurden|ist|sind)\b[^.]{0,60}?\b(?:von|durch)\b[^.]{0,100}?\b(?:übernommen|erworben|gekauft)\b|\b(?:acquired|bought|taken over) by\b", re.IGNORECASE)
_NEW_JOBS = re.compile(r"\b(?:arbeitsplätze|stellen|jobs)\b", re.IGNORECASE)
# Who cooks for others tells about the canteens of its customers.
_FOOD_TRADE = re.compile(r"\b\w*(?:catering|caterer|gastronomie|gastro|menüservice|kantinen|verpflegung)\w*\b", re.IGNORECASE)
_STAFF = re.compile(r"\b(?:\w*mitarbeit\w*|\w*beschäftigt\w*|belegschaft|kolleg\w*|\w*team\w*|azubis?|auszubildende\w*|angestellte\w*|benefits?|employees|staff|colleagues|workforce|people)\b", re.IGNORECASE)
_OWN_CANTEEN = re.compile(rf"\b(?:unser\w*|our)\s+(?:\w+\s+)?{_CANTEEN}", re.IGNORECASE)
_PAYROLL = re.compile(r"\b(?:jobrad|dienstrad\w*|jobticket\w*|(?:vier|4)-tage-woche|(?:four|4)-day (?:work ?)?week|homeoffice\w*|home office|\w*urlaubstage?|betriebskita|workation\w*)\b", re.IGNORECASE)
_BRANCH_HEADLINE = re.compile(r"(?:^|:\s+)(?:die\s+|neue\s+|modernisierte\s+)?(?:filiale|geschäftsstelle|niederlassung|zweigstelle|branch)\b[^.:]*$", re.IGNORECASE)
_HEADLINE = 200  # characters
_LODGING = re.compile(r"\b(?:servicewohnen|mieter\w*|wohnungsbau\w*|wohnungsgenossenschaft\w*|tenants?|bauherr\w*)\b", re.IGNORECASE)
_BUILDING_OF = re.compile(r"s?\s+(?:eine[rs]|unsere[rs]|de[rs]|in|am|an|im|auf|mit|bis|ab|20\d\d)\b", re.IGNORECASE)
_LATELY = re.compile(r"\b(?:jetzt|nun|heute|gerade|kürzlich|soeben|vor kurzem|aktuell|now|just|recently|today)\b", re.IGNORECASE)
_EVENT_KINDS = ("press", "home", "job")  # pages whose publication date is close to the event they report
_AGO = re.compile(r"\bvor\s+(?:\w+\s+){0,2}?(\d+)\s+jahren\b|\b(\d+)\s+years ago\b", re.IGNORECASE)


@dataclass(frozen=True)
class Signal:
    problem: Problem | None
    type: str | None = None
    status: str | None = None
    event_date: str | None = None
    date_basis: str | None = None  # text | heading | published
    stated_on: str | None = None  # a plan without a date of its own: when it was announced
    topic: str | None = None
    expired: bool = False  # the age is the only fault


def signal_types(sentence: str) -> list[tuple[str, int, int]]:
    """Every type the wording fits, with the place of its cue, most telling type first."""
    if len(sentence) > MAX_SENTENCE or _NOT_A_STEP.search(_TRADE.sub(" ", sentence)):
        return []
    out = []
    for kind, patterns in _CUES.items():
        hit = next((m for p in patterns if (m := p.search(sentence))), None)
        if hit:
            out.append((kind, hit.start(), hit.end()))
    return out


def _clause(sentence: str, start: int, end: int) -> str:
    """The part of the sentence around the cue: "Wir sind 2024 umgezogen, und 2027 planen wir einen Anbau"."""
    left = max((m.end() for m in re.finditer(r"[;:]\s|,\s(?:und|and|aber|but|nachdem|während|while)\s|\s(?:und|and)\s(?=(?:\w+\s){0,3}(?:soll|wird|will|plant|planen)\b)", sentence) if m.end() <= start), default=0)
    right = min((m.start() for m in re.finditer(r"[;]\s|,\s(?:und|and|aber|but|nachdem|während|while)\s|\s(?:und|and)\s(?=(?:\w+\s){0,3}(?:soll|wird|will|plant|planen)\b)", sentence) if m.start() >= end), default=len(sentence))
    return sentence[left:right]


def _ahead(clause: str) -> bool:
    clause = re.sub(r"\byou(?:'ll| will) find\b", " ", clause, flags=re.IGNORECASE)  # "Since May you will find us at ..."
    return _FUTURE.search(clause) is not None or _PLANT.search(clause) is not None and _ENGLISH.search(clause) is None


def _status(kind: str, clause: str, when: TextDate | None, document: SourceDocument, *, dated: bool, of_event: bool) -> str | None:
    """None if the wording leaves it open. `when`: the date of the event, `dated`: at least the report has a date.
    `of_event`: the date stands in the sentence, or as a bare year above it, so it is not the date of a news item."""
    # "wurden ... eröffnet" and "wird ... eröffnet" share the participle, so the auxiliary decides.
    future, done = _ahead(clause), _DONE.search(clause)
    if kind == RETURN:
        if future and not _IN_FORCE.search(clause) or when and first_day(when.value) > document.retrieved_at.date():
            return PLANNED
        return IN_FORCE if _IN_FORCE.search(clause) else REPORTED if dated and _PRESENT.search(clause) else None
    if future and done:
        return None
    if future:
        return PLANNED
    if done:
        return COMPLETED
    if kind == GROWTH and _ONGOING.search(clause):
        return IN_PROGRESS
    if when and first_day(when.value) > document.retrieved_at.date():
        return PLANNED
    if kind == FUNDING and when:
        return COMPLETED
    if of_event and when and last_day(when.value) < document.retrieved_at.date():
        if _PRESENT.search(clause) or _SINCE.search(clause) or _FINISHED.search(clause) and _ROOMS.search(clause):
            return COMPLETED
    return REPORTED if dated and _PRESENT.search(clause) else None


def _own_step(document: SourceDocument, span: tuple[int, int], sentence: str, company: CompanyContext) -> bool:
    """The company is named, or it speaks itself, in this sentence or in the text directly in front of it."""
    if _FOR_OTHERS.search(re.sub(r"\b(?:Ihre?[nmrs]?)\b", "", sentence) if _without_name(sentence, company) != sentence else sentence):
        return False
    if _without_name(sentence, company) != sentence or document.own_voice and OWN_VOICE.search(sentence) or _own_headline(document, sentence, company):
        return True
    before = document.source.flat[max(0, span[0] - 400): span[0]]
    if _GROUP_CUE.search(before):
        return False
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", before.strip()) if s.strip()]
    named = _without_name(" ".join((*sentences[-2:], document.title)), company) != " ".join((*sentences[-2:], document.title))
    return named or document.own_voice and bool(sentences) and about_the_company(sentences[-1], company)


def _own_headline(document: SourceDocument, sentence: str, company: CompanyContext) -> bool:
    """On its own press page the company drops most of its name ("Sparkasse eröffnet ..."), or all of it ("Filiale
    Musterstadt eröffnet wieder"). On the website of a group either could mean a sister company."""
    if document.kind != "press" or not document.official or document.shared_site or len(sentence) > _HEADLINE:
        return False
    if _group_website(document, company) or not _site_is_own(document, company, sentence) or organisations(sentence, company):
        return False
    first, said = _words(company.name, company)[:1], [w for w in tokens(sentence) if w not in ("die", "der", "das", "the")][:1]
    return first == said and len(said[0]) >= 4 or _BRANCH_HEADLINE.search(sentence) is not None


def _takeover_problem(sentence: str, start: int, company: CompanyContext) -> Problem | None:
    """The company has to be the buyer, named in front of the verb or of the business it buys."""
    if _TAKEN_OVER.search(sentence):
        return "entity", "the company itself, or somebody else, is taken over"
    before = sentence[:start]
    group = _GROUP_CUE.search(before)
    if group and not any(_GROUP_CUE.search(n) for n in (company.name, company.legal_name) if n):
        return "entity", "a group or a related company is the buyer"
    others = [o for o in organisations(before, company) if not is_own_mention(o[2], company)]
    named = _without_name(before, company) != before or re.search(r"\b(?:wir|we)\b", before, re.IGNORECASE)
    if not named or others and _without_name(before[others[-1][1]:], company) == before[others[-1][1]:]:
        return "entity", "the sentence does not say that the company is the buyer"
    if any(is_own_mention(o[2], company) for o in organisations(sentence[start:], company)):
        return "entity", "somebody takes over the company"
    return None


_PLACE_AND_DATE = re.compile(r"[A-ZÄÖÜ][^\d.:;!?]{2,70}?[,–|-]\s*(?:den\s+)?$")  # "Musterstadt, 2. Dezember 2026. Das Unternehmen ..."


def _opening_date(line: str) -> TextDate | None:
    """The date with which the text of a news item opens, behind the place."""
    first = next(iter(dates_in(line[:140])), None)
    return first if first and len(first.value) == 10 and _PLACE_AND_DATE.fullmatch(line[: first.start]) else None


def owner_span(document: SourceDocument, span: tuple[int, int]) -> tuple[int, int]:
    """"Die Beispiel Catering GmbH betreibt unsere Kantine": the words behind the name say whose canteen it is."""
    s, e = document.source.sentence(*span)
    own = _OWN_CANTEEN.search(document.source.flat[s:e])
    return (min(span[0], s + own.start()), max(span[1], s + own.end())) if own else span


def _dateline(document: SourceDocument) -> TextDate | None:
    """The date at the top of a single press article. A list of articles has several, so none of them counts."""
    if document.kind != "press":
        return None
    found = {d.value: d for line in document.source.text.split("\n") if (d := _opening_date(line))}
    return next(iter(found.values())) if len(found) == 1 and last_day(next(iter(found))) <= document.retrieved_at.date() else None


def _bare_date(line: str) -> bool:
    dated = dates_in(line)
    return bool(dated) and len(re.sub(r"\W", "", line)) - sum(len(re.sub(r"\W", "", line[d.start:d.end])) for d in dated) <= 25


def _event_date(document: SourceDocument, sentence: str, at: tuple[int, int], span: tuple[int, int]) -> tuple[TextDate | None, str | None]:
    near = sorted(dates_in(sentence), key=lambda d: max(d.start - at[1], at[0] - d.end, 0))
    if near:
        return near[0], "text"
    since = [d for d in dates_in(sentence, with_starts=True) if re.search(r"\b(?:seit|since)\W+(?:\w+\W+)?$", sentence[max(0, d.start - 20): d.start], re.IGNORECASE)]
    if since:  # "Seit März 2026 finden Sie uns in neuen Räumen": the day it happened
        return since[0], "text"
    source: SourceText = document.source
    below = source.line_after(span[1] - 1)
    if opening := _opening_date(below):  # the text under a headline says when; the line above belongs to the item before
        return opening, "heading"
    if len(below) <= 80 and _bare_date(below) and _bare_date(source.line_before(span[0])) and len(dates_in(below)[0].value) == 10:
        return None, None  # date, headline, date: nobody can tell which one belongs to it
    cursor = span[0]
    for _ in range(3):  # a timeline or a news list shows the date on a line of its own above the entry
        line = source.line_before(cursor)
        if not line or len(line) > 80:
            break
        if _bare_date(line):
            return dates_in(line)[-1], "heading"
        cursor = max(0, source.text.rfind("\n", 0, cursor))
    if document.published_on:
        return TextDate(document.published_on, 0, 0), "published"
    top = _dateline(document)
    return (top, "published") if top else (None, None)


def check_signal(document: SourceDocument, span: tuple[int, int], company: CompanyContext, wanted: str | None = None) -> Signal:
    """Judge the sentence at `span`. `wanted` limits the answer to one type."""
    s, e = document.source.sentence(*span)
    sentence = document.source.flat[s:e]
    types = [t for t in signal_types(sentence) if wanted in (None, t[0])]
    if not types:
        return Signal(("meaning", "the sentence does not state such an event"))
    if _NEGATED.search(sentence) or _WISH.search(sentence):
        return Signal(("meaning", "the sentence denies it or only considers it"))
    if types[0][0] == RETURN and _BACK_FROM.search(sentence):
        return Signal(("meaning", "it is about being back after a break or about work at a customer"))
    if not _own_step(document, (s, e), sentence, company):
        return Signal(("entity", "the sentence does not say that the company itself does this"))
    if _CLIENTS.search(sentence):
        return Signal(("entity", "it is done for or by a customer"))
    if _CUSTOMERS_FIRST.match(sentence) or _THEIR_STEP.search(sentence):
        return Signal(("entity", "customers or partners do this"))
    if types[0][0] != BENEFITS and _OTHER_ACTOR.search(sentence) and not re.search(r"\b(?:wir|we)\b", sentence, re.IGNORECASE) and _without_name(sentence, company) == sentence:
        return Signal(("entity", "somebody else does this"))
    kind, start, end = types[0]
    clause = _clause(sentence, start, end)
    takeover = kind == EXPANSION and any(re.search(p, sentence[start:end], re.IGNORECASE) for p in _TAKEOVER)
    if takeover and (problem := _takeover_problem(sentence, start, company)):
        return Signal(problem, kind)
    meals = kind == WORKPLACE and re.search(_CANTEEN, sentence, re.IGNORECASE) is not None
    if meals and _FOOD_TRADE.search(f"{company.name} {company.legal_name or ''}") and not _STAFF.search(sentence):
        return Signal(("entity", "the company runs canteens for others"), kind)
    if kind == BENEFITS and not (_STAFF.search(sentence) or _PAYROLL.search(sentence)):
        return Signal(("meaning", "the sentence does not say that it is for the company's own employees"), kind)
    planned = _ahead(clause) and not _DONE.search(clause)
    # The date of another half of the sentence ("2024 wurde der Bau begonnen; er wird ...") does not date a plan.
    when, basis = _event_date(document, clause if planned else sentence, (start, end), (s, e))
    if basis == "published" and document.kind not in _EVENT_KINDS:
        when, basis = None, None
    if _HISTORY.search(sentence) and not (when and basis == "text"):
        return Signal(("time", "the sentence tells the history of the company"), kind)
    today = document.retrieved_at.date()
    status = _status(kind, clause, when if basis != "published" else None, document, dated=when is not None,
                     of_event=when is not None and (basis == "text" or basis == "heading" and len(when.value) == 4))
    if kind == NEW_SITE and re.match("neubau", sentence[start:end], re.IGNORECASE) and not (_ONE_BUILDING.search(sentence[:start]) or _BUILDING_OF.match(sentence[end:])):
        return Signal(("meaning", "it names a kind of building work, not a building of the company"), kind)
    if kind == NEW_SITE and _COMPOUND.match(sentence, end):
        return Signal(("meaning", "it names a field of work, not a building of the company"), kind)
    if kind == NEW_SITE and re.search(r"^neubau", sentence[start:end], re.IGNORECASE) and _LODGING.search(f"{company.name} {company.legal_name or ''} {document.source.flat[s: e + 200]}"):
        return Signal(("entity", "it is a building for tenants, not a place of work of the company"), kind)
    if kind == NEW_SITE and _without_name(sentence, company) == sentence and not OWN_VOICE.search(sentence) and re.match(r"\W*[\w\-]+\s*\(", sentence):
        return Signal(("entity", "the sentence names something else that opens"), kind)
    if kind == NEW_SITE and re.search(r"neubau$", sentence[start:end], re.IGNORECASE) and (built := _BUILT_FOR.match(sentence, end)) and not re.search(_PLACE, built.group(), re.IGNORECASE):
        return Signal(("entity", "it is a building for somebody else"), kind)
    if status == COMPLETED and not when and not _LATELY.search(sentence):
        told = re.findall(r"(?<![\d.,\-/])(?:19|20)\d\d(?![\d]|[.,]\d)", document.source.flat[max(0, s - 250): s])
        if told and int(told[-1]) < today.year - MAX_AGE_YEARS:
            return Signal(("time", f"the text in front of it speaks of {told[-1]}"), kind)
    # A dated article may say it too, but only new jobs or a number make it more than a phrase.
    if kind == GROWTH and not re.search(r"\d", clause) and not (when and (basis != "published" or _NEW_JOBS.search(clause))):
        return Signal(("meaning", "a general statement that the team is growing, without a number or a date"), kind)
    topic = "meals" if meals else "takeover" if takeover else None
    if status is None or status not in _ALLOWED[kind]:
        return Signal(("status", "the wording leaves open whether it is planned or has happened"), kind)
    if status in (COMPLETED, IN_FORCE) and when and first_day(when.value) > today:
        return Signal(("status", "it is told as done, but its date lies ahead"), kind)
    ago = _AGO.search(sentence)
    value = when.value if when else None
    if ago and not value:
        value, basis = str(today.year - int(ago[1] or ago[2])), "text"
    year = last_day(value).year if value else None
    old = year is not None and year < today.year - MAX_AGE_YEARS
    announced = None
    if status in (PLANNED, REPORTED) and basis in ("heading", "published"):
        value, announced = None, value
    problem = ("time", f"it is from {value or announced}") if old else None
    return Signal(problem, kind, status, value, basis, announced, topic, expired=old)

