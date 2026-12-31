"""The model proposes, this module decides.

A quotation that exists on the page is not enough: it must directly support the value, the entity, the location, the
scope and the meaning. The first check that fails rejects the claim, and its name and reason are kept. The confidence
a method reports is copied into the finding and read by no check. Anything ambiguous is rejected.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from app.discovery.normalize import canonical_domain, legal_form, name_similarity, normalize_postcode, normalize_street, registrable_domain, tokens
from app.research.attribution import JOB_AD, OWN_VOICE, client_problem, instruction_problem, is_own_name, names_the_company, organisations, owner_problem, same_town
from app.research.claims import ClaimField, CompanyContext, Finding, Outcome, ProposedClaim, Site
from app.research.documents import SourceDocument
from app.research.frames import is_filled, is_job, offered_to_staff, own_site, own_step, seeks, states_business
from app.research.headcount import MAX_AGE_YEARS, check_headcount, parse_count
from app.research.people import check_decision_maker
from app.research.text import clean

Problem = tuple[str, str]
MAX_QUOTATION = 600

_NEGATED = re.compile(r"\b(?:kein(?:e[nrms]?)?|nicht|ohne|weder|leider|no|not|without|don't|doesn't)\b", re.IGNORECASE)
_FUTURE = re.compile(r"\b(?:geplant\w*|planen|plant|künftig\w*|zukünftig\w*|demnächst|bald|soll(?:en)?|entsteht|planned|will be|soon|upcoming)\b", re.IGNORECASE)
_FORMER = re.compile(r"\b(?:ehemalig\w*|frühere[rnms]?|damals|einst|geschlossen|bis (?:19|20)\d\d|former\w*|closed)\b", re.IGNORECASE)
# The reader is an employer: the page sells canteens, vouchers or benefits.
_SOLD = re.compile(
    r"\b(?:ihre[nmrs]?|your)\s+(?:\w+\s+)?(?:mitarbeit\w*|beschäftigt\w*|belegschaft|unternehmen\w*|betrieb\w*|kantine\w*|team|employees|staff|company|canteen)\b"
    r"|\bfür (?:unternehmen|arbeitgeber|firmen|kantinen|betriebe)\b|\bfor (?:companies|employers|canteens)\b|\b(?:unsere|our) (?:produkte|lösungen|products|solutions)\b",
    re.IGNORECASE)
_STAFF_CONTEXT = re.compile(
    r"arbeitgeber|benefits|deine vorteile|erwartet dich|dich erwartet|bieten wir (?:dir|unseren mitarbeit)|wir (?:dir|unseren mitarbeit\w*) bieten|perks", re.IGNORECASE)
_STAFF_URL = re.compile(r"karriere|career|job|stelle|benefit|arbeitgeber|arbeiten", re.IGNORECASE)

_CANTEEN = r"(?:betriebs|werks|firmen|mitarbeiter|haus)?(?:kantine|canteen|cafeteria)\b|(?:betriebs|mitarbeiter|personal|presse|werks)restaurant\b|\bcasino\b|staff restaurant"
_MEAL_KINDS = {
    "canteen": re.compile(_CANTEEN, re.IGNORECASE),
    "no_canteen": re.compile(_CANTEEN, re.IGNORECASE),
    "subsidy": re.compile(
        r"(?:essens|mittags|verpflegungs|kantinen|menü|lunch)-?\s?(?:zuschuss|zuschüsse|geld|gutschein\w*|marken|schecks?|zulage|voucher\w*|subsid\w*|allowance)"
        r"|(?:zuschuss|zuschüsse|bezuschusst\w*|subsidi[sz]ed)\b[^.\n]{0,40}(?:mittag|essen|verpflegung|lunch|meal|kantine)|meal (?:voucher|allowance|subsid)\w*|edenred|sodexo|lunchit|hrmony", re.IGNORECASE),
    "catering": re.compile(
        r"catering|(?:gemeinsame[sn]?|kostenlose[sn]?|frische[sn]?|tägliche[sn]?|regelmäßige[sn]?|gratis|free|warme[sn]?)\s+(?:\w+\s+)?(?:mittagess\w*|lunch|mittagstisch|meals?|essen)"
        r"|mittagess\w*|mittagstisch|mittagsverpflegung|essenslieferung", re.IGNORECASE),
}
_BENEFIT = re.compile(
    r"home-?\s?office|mobile\w* arbeit|remote|workation|gleitzeit|flexib\w*|arbeitszeit|teilzeit|vier-tage|4-tage|altersvorsorge|altersversorgung|pension|vermögenswirksam|\bVWL\b"
    r"|urlaub|vacation|holiday|sonderzahlung|bonus|prämie|weihnachtsgeld|urlaubsgeld|gehalt|vergütung|salary|tarif|weiterbild|fortbild|schulung|training|akademie|entwicklungsmöglich"
    r"|fahrrad|jobrad|job-?rad|\bbike|jobticket|deutschlandticket|fahrtkosten|firmenwagen|dienstwagen|parkpl|parking|tankgutschein|gutschein|sachbezug|zuschuss|rabatt|discount|corporate benefits"
    r"|gesundheit|fitness|urban sports|wellpass|sport|massage|betriebsarzt|health|kinder|kita|familie|family|obst|fruit|getränke|drinks|kaffee|coffee|snacks|teamevent|firmenfeier|events|feste"
    r"|unbefristet|krankenversicherung|unfallversicherung|insurance|hund|mitarbeiterbeteiligung|mitarbeiterwohnung", re.IGNORECASE)
_HIRING_CUE = re.compile(
    r"wir suchen|suchen wir|gesucht|stellenangebot|offene\w* (?:stelle|position)|stellenausschreibung|zum nächstmöglichen|verstärkung|we are (?:hiring|looking)|open position|vacanc|join (?:us|our team)", re.IGNORECASE)
_NO_JOBS = re.compile(r"(?:keine|derzeit nicht|aktuell nicht|no)\s+(?:\w+\s+){0,2}(?:offenen?|freien?|open|vakan\w*|current)?\s*(?:stellen|positionen|positions|vacancies|openings)", re.IGNORECASE)
_MOVES = r"\b(?:zieht|ziehen)\s+(?:(?:wir|bald|nun|jetzt|(?:im )?(?:\w+ )?20\d\d)\s+){0,2}um\b(?!\s+(?:die|der|das|den|eine?n?|jede\w*|sie|ihn|\d))"  # "Mustertec zieht um", not "wir ziehen Sie um"
_SIGNALS = {
    "new_site": re.compile(r"neubau|neue[rnsm]?\s+(?:\w+\s+)?(?:standort|gebäude|werk|büro|halle|firmensitz|zentrale|niederlassung|räume)|umzug|umgezogen|umziehen|" + _MOVES + r"|erweiterungsbau|spatenstich|grundstein|eröffn|einweihung"
                           r"|new (?:\w+ )?(?:site|building|office|plant|location|headquarters)|relocat|moved to|opened|opening", re.IGNORECASE),
    "growth": re.compile(r"\bwächst|wachs(?:en|tum|end)|gewachsen|expan|neue (?:mitarbeit|kolleg|arbeitspl|stellen)|growing|growth|new (?:employees|jobs|colleagues)", re.IGNORECASE),
    "investment": re.compile(r"investi|finanzierungsrunde|funding|millionen euro|mio\.? (?:€|euro)", re.IGNORECASE),
}

_BUILDING = r"standort|gebäude|werk\b|werke?s?\b|büro|halle|sitz\b|zentrale|niederlassung|räum|filiale|neubau|umzug|umgezogen|umziehen|anbau|erweiterungsbau|site|building|office|plant|location|headquarters|relocat|" + _MOVES
# "Wir eröffnen neue Perspektiven" and "wir investieren viel Zeit" are not signals.
_SIGNAL_OBJECT = {
    "new_site": re.compile(_BUILDING, re.IGNORECASE),
    "growth": re.compile(rf"{_BUILDING}|\b(?:wir|we|team\w*|mitarbeit\w*|kolleg\w*|belegschaft|umsatz\w*|unternehmen|employees|staff|revenue|company)\b", re.IGNORECASE),
    "investment": re.compile(rf"{_BUILDING}|€|\beuro|million|\bmio|maschine|anlage|machine|finanzierungsrunde|funding", re.IGNORECASE),
}


_AUTHORITY = re.compile(
    r"\b(?:amtsgericht|registergericht|handelsregister|aufsichtsbehörde|kammer|finanzamt|gewerbeamt|landratsamt|gerichtsstand|schlichtungsstelle|datenschutzbeauftragte\w*|landesamt|berufsgenossenschaft|messe)\b", re.IGNORECASE)
_THIRD_PARTY = re.compile(r"\b(?:händler|fachhändler|vertriebspartner|vertretung(?:en)?|handelsvertret\w*|partners?|kunden?|projekt(?:e|ort)?|referenz\w*|baustelle|dealer|distributor|customer|lieferant\w*|hosting|hoster|webdesign)\b", re.IGNORECASE)
# Whose address is it? The nearest line above it that names somebody decides.
_OTHER_HOLDER = re.compile(
    r"\w*behörde\w*|\w*anstalt\b|landeszentrale|\w*schlichtungsstelle\w*|bundesamt\w*|\w*verband\w*|\w*beauftragte\w*|ministerium|\w*kammer\b|\bamt\b|\w*aufsicht\w*|datenschutz\w*"
    r"|\w*agentur\b|konzeption|gestaltung|design|umsetzung|realisierung|programmierung|webseite|hotel\w*|\w*klinik\w*|\w*kanzlei|\w*steuerberat\w*|\w*anwält\w*|\w*anwalt|wirtschaftsprüf\w*|notar\w*|authority|data protection|ombuds\w*|agency", re.IGNORECASE)
_ADDRESS_HEADING = re.compile(
    r"\b(?:standorte?|adresse|anschrift|hausanschrift|postanschrift|kontakt(?:daten)?|hauptsitz|firmensitz|zentrale|niederlassung|filiale|geschäftsstelle|büro|werk|besuchen sie uns|so finden sie uns"
    r"|contact|address|locations?|offices?|headquarters|plant)\b", re.IGNORECASE)
_ADDRESS_LINES = 6
_HEADING_WORD = re.compile(r"weitere\w*|unsere?|alle|ihre?|die|das|der|so|hier|nord|süd|ost|west|deutschland|germany|und|our|further|other|main|the", re.IGNORECASE)
_SITE_KINDS = {
    "production": re.compile(r"werk\b|werke\b|produktion|fertigung|produzier|gefertigt|fertigen|plant\b|manufactur|production|factory", re.IGNORECASE),
    "office": re.compile(r"büro|office|verwaltung|geschäftsstelle|niederlassung|kanzlei|studio", re.IGNORECASE),
    "headquarters": re.compile(r"haupt(?:sitz|verwaltung|niederlassung)|firmensitz|stammsitz|stammhaus|zentrale|headquarter|\bsitz\b", re.IGNORECASE),
}
_SITE_WORD = re.compile(r"standort|niederlassung|sitz|zentrale|werk\b|büro|filiale|geschäftsstelle|stammhaus|produktion|fertigung|ansässig|location|site|office|plant|headquarter|based in|branch", re.IGNORECASE)
_POSTAL_ADDRESS = re.compile(r"(?:D-)?(\d{5})\s+[A-ZÄÖÜ]")


_NAME_JUNK = re.compile(r"^(?:der|die|das|den|dem|the|bei|von|firma|impressum|copyright\w*)\b|\b(?:geschäftsführer\w*|inhaber\w*|willkommen|gehört|sind|ist)\b", re.IGNORECASE)


class _Claim:
    """One claim at one place in one document, with the text the field checks need."""

    def __init__(self, claim: ProposedClaim, document: SourceDocument, company: CompanyContext, span: tuple[int, int]) -> None:
        self.claim, self.document, self.company = claim, document, company
        self.start, self.end = span
        self.quote = document.source.flat[self.start: self.end]
        self.value = clean(claim.value).replace("\n", " ")
        self.scope: str | None = None
        self.place = claim.place
        self.site: Site | None = None
        self.detail = claim.detail
        self.as_of: str | None = None
        self.details: dict[str, object] = {}

    def value_span(self) -> tuple[int, int] | None:
        """Where the value stands inside the quotation. Case is ignored, and a comma may stand for a line break."""
        words = [re.escape(w) for w in re.split(r"[\s,]+", self.value) if w]
        found = re.search(rf"(?<!\w){r'[ ,]+'.join(words)}(?!\w)", self.quote, re.IGNORECASE) if words else None
        return (self.start + found.start(), self.start + found.end()) if found else None

    def around(self, size: int) -> str:
        return self.document.source.flat[max(0, self.start - size): self.end + size]

    def sentence_at(self, span: tuple[int, int]) -> str:
        s, e = self.document.source.sentence(*span)
        return self.document.source.flat[s:e]


def _verbatim(c: _Claim) -> tuple[Problem | None, tuple[int, int]]:
    span = c.value_span()
    if span is None:
        return ("value", "the quotation does not contain the value"), (c.start, c.end)
    if len(c.value) < 3:
        return ("value", "the value is too short to mean anything"), span
    return None, span


def _named(sentence: str, company: CompanyContext) -> bool:
    return names_the_company(OWN_VOICE.sub("", sentence), company)


def _owner(c: _Claim, span: tuple[int, int]) -> Problem | None:
    reason = owner_problem(c.document, *span, c.company)
    return ("entity", reason) if reason else None


def _legal_name(c: _Claim) -> Problem | None:
    problem, _ = _verbatim(c)
    if problem:
        return problem
    if _NAME_JUNK.search(c.value):
        return "value", "the value contains words that are not part of a name"
    if not legal_form(c.value) and not re.search(r"\be\. ?V\b", c.value):
        return "meaning", "the value has no legal form"
    if not is_own_name(c.value, c.company) or name_similarity(c.value, c.company.name) < 0.5 and not c.company.legal_name:
        return "entity", f"\"{c.value}\" is not clearly this company"
    return None


def _website(c: _Claim) -> Problem | None:
    domain, own = (registrable_domain(canonical_domain(x)) for x in (c.value, c.company.website))
    if not domain or not re.search(rf"(?<![\w\-]){re.escape(domain)}(?![\w\-])", c.quote, re.IGNORECASE):
        return "value", "the quotation does not contain the web address"
    if domain != own or "@" in c.value:
        return "entity", f"{domain} is not the company's known website"
    if re.search(rf"@(?:[\w\-]+\.)*{re.escape(domain)}", c.quote) and not re.search(rf"(?<!@)(?:www\.|//){re.escape(domain)}", c.quote, re.IGNORECASE):
        return "meaning", "the quotation contains an e-mail address, not a website"
    return None


def _industry(c: _Claim) -> Problem | None:
    problem, span = _verbatim(c)
    if problem:
        return problem
    sentence = c.sentence_at(span)
    if not names_the_company(c.quote, c.company):
        return "entity", "the quotation does not say that this is the company's own business"
    if not states_business(sentence, c.value) or _NEGATED.search(sentence):
        return "meaning", "the quotation does not say what the company does"
    if _HIRING_CUE.search(sentence):
        return "meaning", "it is a job advertisement, not a description of the business"
    return _owner(c, span)


def _address_holder(c: _Claim, postcode_at: int) -> str | None:
    """"own", "other", or None when nobody is named. A postal address alone says nothing about whose it is: imprints
    also carry those of authorities, arbitration boards, data protection officers and web agencies."""
    text = c.document.source.text
    here = normalize_street(" ".join(text[:postcode_at].split("\n")[-2:]))
    postcode = text[postcode_at:].removeprefix("D-")[:5]
    if any(s.postcode == postcode and re.search(rf"(?<!\w){re.escape(normalize_street(s.street))}(?!\w)", here)
           for s in c.company.sites if s.street and normalize_street(s.street)):
        return "own"  # the address already known for this company
    lines = text[:postcode_at].split("\n")[-_ADDRESS_LINES:]
    unknown = False  # a line that names something nobody can place: "Kontakt / Beispielwerk / Beispielgasse 3"
    town = tokens(text[postcode_at: postcode_at + 60])
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].strip(" ,|•·-–")
        if not re.search(r"[^\W\d_]", line):
            continue
        # A long name may be broken over two lines: "Verlag Musterpresse / Druckhaus GmbH & Co. KG".
        if is_own_name(line, c.company) or i and organisations(line) and is_own_name(f"{lines[i - 1].strip()} {line}", c.company):
            return "own"
        if _AUTHORITY.search(line) or _THIRD_PARTY.search(line) or _OTHER_HOLDER.search(line):
            return "other"
        if names_the_company(line, c.company):
            return "own"
        if organisations(line):
            return "other"
        line = line.split(":")[0]  # "Adresse: Beispielgasse 3"
        if len(line.split()) <= 6 and _ADDRESS_HEADING.search(line):
            others = [w for w in re.findall(r"[^\W\d_][\w\-]*", _ADDRESS_HEADING.sub(" ", line)) if w[0].isupper() and not _HEADING_WORD.fullmatch(w)]
            if unknown or not all(set(tokens(w)) <= set(town) for w in others):
                return None
            above = next((x for x in reversed(lines[:i]) if x.strip()), "")  # "Landesbehörde / Kontakt / Beispielgasse 3"
            foreign = _AUTHORITY.search(above) or _THIRD_PARTY.search(above) or _OTHER_HOLDER.search(above) or organisations(above)
            return "other" if foreign and not names_the_company(above, c.company) else "own"
        unknown = unknown or not re.search(r"\d", line)  # a line with a number is the street
    return None


def _location(c: _Claim) -> Problem | None:
    problem, span = _verbatim(c)
    if problem:
        return problem
    sentence, value = c.sentence_at(span), c.value
    before = c.document.source.flat[max(0, span[0] - 60): span[0]]
    postal = _POSTAL_ADDRESS.search(c.quote)
    holder = _address_holder(c, c.start + postal.start()) if postal else None
    if holder != "own" and (_AUTHORITY.search(sentence[: 200]) or _AUTHORITY.search(before)):
        return "entity", "the address or town belongs to an authority, a court or an event"
    if holder != "own" and (_THIRD_PARTY.search(sentence) or _THIRD_PARTY.search(before)):
        return "entity", "the place belongs to a dealer, partner, customer or project"
    if _FUTURE.search(sentence) or _FORMER.search(sentence) or _NEGATED.search(sentence):
        return "time", "the text does not describe a current site"
    if postal and holder != "own":
        return "entity", "the page does not say that this is the company's address" if holder is None else "the address belongs to somebody else"
    if not postal and not _SITE_WORD.search(c.quote):
        return "meaning", "the quotation names a place but not a site of the company"
    if not postal and not own_site(sentence, c.place or value, named=_named(sentence, c.company)):
        return "meaning", "the sentence does not say that the company has this site"
    town = c.place or value
    if not re.search(rf"(?<!\w){re.escape(town)}(?!\w)", c.quote):
        return "location", f"the quotation does not name {town}"
    if c.detail:
        stated = {kind for kind, cue in _SITE_KINDS.items() if cue.search(c.quote)}
        if stated and c.detail not in stated:
            return "meaning", f"the quotation does not say that the site is \"{c.detail}\""
        c.detail = c.detail if stated else None  # a bare address does not say what is there: unknown
    reason = client_problem(c.document, *span) if holder == "own" else owner_problem(c.document, *span, c.company)
    if reason:
        return "entity", reason
    postcode = normalize_postcode(c.quote)
    matches = [
        s for s in c.company.sites
        if (postcode == normalize_postcode(s.postcode) if postcode and s.postcode else same_town(town, s.town))
        and (not (s.street and postal) or normalize_street(s.street) in normalize_street(c.quote))
    ]
    c.site = matches[0] if len(matches) == 1 else None
    return None


def _employee_count(c: _Claim) -> Problem | None:
    value = parse_count(c.claim.value)
    if value is None:
        return "value", "the value is not one whole number"
    result = check_headcount(
        c.document, (c.start, c.end), value, c.claim.scope, c.claim.place, c.claim.as_of, c.company)
    c.value, c.scope, c.place, c.site, c.as_of = str(value), result.scope, result.place, result.site, result.as_of
    if result.place_from:
        c.details["place_from"] = result.place_from
    return result.problem


def _for_own_staff(c: _Claim, span: tuple[int, int], sentence: str | None = None) -> Problem | None:
    """Canteens and benefits: offered to the company's own people, not sold and not merely mentioned."""
    sentence = sentence or c.sentence_at(span)
    near = c.document.source.flat[max(0, span[0] - 250): span[1] + 250]
    if _SOLD.search(sentence) or _SOLD.search(near) and not _STAFF_URL.search(c.document.url):
        return "meaning", "the page offers this to other companies"
    before = c.document.source.flat[max(0, span[0] - 600): span[0]]
    staff_page = bool(_STAFF_URL.search(c.document.url) or JOB_AD.search(c.document.source.flat) or _STAFF_CONTEXT.search(before))
    if not offered_to_staff(sentence, before, near, staff_page=staff_page):
        return "meaning", "the text does not say that it is for the company's own employees"
    if _FUTURE.search(sentence) or _FORMER.search(sentence):
        return "time", "the text does not describe the current situation"
    if re.search(r"\.(?:com|de)\b|©|\bfoto\b|shutterstock|adobe ?stock", sentence, re.IGNORECASE):
        return "meaning", "it is an image credit or a link"
    return _owner(c, span)


def _meals(c: _Claim) -> Problem | None:
    kind = _MEAL_KINDS.get(c.detail or "")
    if kind is None:
        return "meaning", "the claim does not say what kind of meal arrangement it is"
    found = kind.search(c.quote)
    if not found:
        return "meaning", "the quotation does not mention it; missing evidence proves neither a canteen nor its absence"
    span = (c.start + found.start(), c.start + found.end())
    if c.detail != "no_canteen" and c.value_span() is None:
        return "value", "the quotation does not contain the value"
    sentence = c.sentence_at(span)
    denied = re.search(rf"\b(?:kein(?:e[nr]?)?|ohne|no|without)\s+(?:\w+\s+){{0,2}}(?:{_CANTEEN})|\b(?:nicht|not)\b[^.]{{0,40}}(?:{_CANTEEN})", sentence, re.IGNORECASE)
    if c.detail == "no_canteen":
        if not denied:
            return "meaning", "the quotation does not say that there is no canteen"
        c.value = found.group()
        return _for_own_staff(c, span)
    if denied or _NEGATED.search(sentence):
        return "meaning", "the sentence contains a negation"
    if re.search(r"in der nähe|in der umgebung|nebenan|benachbart|fußläufig|nearby|kantinen\b", sentence, re.IGNORECASE):
        return "meaning", "it is not the company's own arrangement"
    return _for_own_staff(c, span)


def _benefit(c: _Claim) -> Problem | None:
    problem, span = _verbatim(c)
    if problem:
        return problem
    if not _BENEFIT.search(c.value):
        return "meaning", "the value is not a recognisable employee benefit"
    if _NEGATED.search(c.sentence_at(span)):
        return "meaning", "the sentence contains a negation"
    return _for_own_staff(c, span)


def _decision_maker(c: _Claim) -> Problem | None:
    return check_decision_maker(c.document, (c.start, c.end), c.value, c.detail and clean(c.detail).replace("\n", " "), c.company)


def _recent(c: _Claim) -> Problem | None:
    """News pages keep old entries. A dated sentence decides; an undated one stays undated."""
    years = [int(y) for y in re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", c.quote + " " + c.document.source.line_before(c.start))]
    current = c.document.retrieved_at.year
    if not years:  # a timeline has the year on a line of its own, above the heading of the entry
        above = [line.strip() for line in c.document.source.text[: c.start].rstrip().split("\n")[-3:]]
        years = [int(line) for line in above if re.fullmatch(r"(?:19|20)\d\d", line)][-1:]
    ago = re.search(r"\b(?:seit|vor)\s+(?:\w+\s+){0,2}(\d+)\s+jahren\b|\b(\d+)\s+years ago\b", c.sentence_at((c.start, c.end)), re.IGNORECASE)
    if c.claim.field is ClaimField.BUYING_SIGNAL and not years and ago and int(ago.group(1) or ago.group(2)) > MAX_AGE_YEARS:
        return "time", "the sentence says that it happened years ago"
    if years:
        c.as_of = str(max(years))
        if max(years) < current - MAX_AGE_YEARS:
            return "time", f"it is from {max(years)}"
    return None


def _hiring(c: _Claim) -> Problem | None:
    problem, span = _verbatim(c)
    if problem:
        return problem
    if _NO_JOBS.search(c.around(200)) or is_filled(c.around(200)):
        return "meaning", "the page says that there are no open positions"
    title_marked = JOB_AD.search(c.document.source.flat[span[0]: span[1] + 20])
    if re.search(r"\b(?:suchten|suchte|gesucht wurde)\b", c.sentence_at(span)):
        return "time", "the search is over"
    listed = is_job(c.value) and _STAFF_URL.search(c.document.url) and _HIRING_CUE.search(c.quote)
    if not title_marked and not listed and not seeks(c.value, c.sentence_at(span)):
        return "meaning", "the quotation does not say that the position is open"
    if not re.search(r"[A-Za-zÄÖÜäöüß]{4}", JOB_AD.sub("", c.value)) or _HIRING_CUE.fullmatch(c.value):
        return "value", "the value is not a job title"
    return _recent(c) or _owner(c, span)


def _buying_signal(c: _Claim) -> Problem | None:
    problem, span = _verbatim(c)
    if problem:
        return problem
    cue = _SIGNALS.get(c.detail or "")
    if cue is None or not cue.search(c.quote):
        return "meaning", "the quotation does not state such a signal"
    if not _SIGNAL_OBJECT[c.detail].search(c.sentence_at(span)):
        return "meaning", "the sentence does not say what is opened, invested in or growing"
    if _NEGATED.search(c.sentence_at(span)):
        return "meaning", "the sentence contains a negation"
    if not own_step(c.sentence_at(span), named=_named(c.sentence_at(span), c.company)):
        return "entity", "the sentence does not say that the company itself does this"
    return _recent(c) or _owner(c, span)


Checks = Mapping[ClaimField, Callable[[_Claim], "Problem | None"]]
_CHECKS: Checks = {
    ClaimField.LEGAL_NAME: _legal_name, ClaimField.WEBSITE: _website, ClaimField.INDUSTRY: _industry,
    ClaimField.LOCATION: _location, ClaimField.EMPLOYEE_COUNT: _employee_count, ClaimField.MEALS: _meals,
    ClaimField.BENEFIT: _benefit, ClaimField.DECISION_MAKER: _decision_maker, ClaimField.HIRING: _hiring,
    ClaimField.BUYING_SIGNAL: _buying_signal,
}


def _judge(claim: ProposedClaim, document: SourceDocument, company: CompanyContext, checks: Checks) -> tuple[Problem | None, _Claim | None]:
    if len(claim.quotation) > MAX_QUOTATION:
        return ("quotation", "the quotation is too long to support one fact"), None
    spans = document.source.find(claim.quotation)
    if not spans:
        return ("quotation", "the quotation does not occur in the named source"), None
    injected = instruction_problem(document)
    if injected:
        return ("injection", injected), None
    if not claim.entity.strip() or not (is_own_name(claim.entity, company) or _refers_to_company(claim.entity, company)):
        return ("entity", f"the claim itself is about \"{claim.entity}\""), None
    # The same words can stand in several places. If one of them is a rejected context, the quotation proves nothing.
    judged = None
    for span in spans:
        judged = _Claim(claim, document, company, span)
        problem = checks[claim.field](judged)
        if problem:
            return problem, judged
    return None, judged


def _refers_to_company(entity: str, company: CompanyContext) -> bool:
    """The model may answer with the domain or a shortened name. The quotation is still checked for its owner."""
    if registrable_domain(canonical_domain(entity)) == registrable_domain(canonical_domain(company.website)):
        return True
    return name_similarity(entity, company.name) >= 0.9 and not re.search(r"gruppe|group|holding|konzern", entity, re.IGNORECASE)


def validate_claim(
    claim: ProposedClaim, documents: Mapping[str, SourceDocument], company: CompanyContext, *, method: str = "ai",
    checks: Checks = _CHECKS,
) -> Finding:
    """Judge one claim. `documents` maps the source ids the method was given to the full documents."""
    document = documents.get(claim.source.strip().strip("[]"))
    if document is None:
        problem, judged = ("quotation", f"unknown source \"{claim.source[:40]}\""), None
    else:
        problem, judged = _judge(claim, document, company, checks)
    counted = claim.field is ClaimField.EMPLOYEE_COUNT
    return Finding(
        field=claim.field,
        value=judged.value if judged and judged.value else claim.value,
        quotation=claim.quotation,
        source_url=document.url if document else "",
        retrieved_at=document.retrieved_at if document else None,
        entity=claim.entity,
        method=method,
        outcome=Outcome.REJECTED if problem else Outcome.SUPPORTED,
        scope=(judged.scope if judged and not problem else claim.scope) if counted else None,
        place=judged.place if judged and not problem else claim.place,
        site=judged.site if judged and not problem else None,
        detail=judged.detail if judged else claim.detail,
        as_of=judged.as_of if judged else None,
        confidence=claim.confidence,
        failed_check=problem[0] if problem else None,
        reason=problem[1] if problem else None,
        details=judged.details if judged else {},
    )
