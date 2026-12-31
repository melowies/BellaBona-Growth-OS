"""The checks of Phase 4C: those of Phase 4A plus the wider values, rules for third-party pages, and age as a fault of its
own. A claim whose only fault is its age is marked `expired`, so that it can be shown as history."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime

from app.research import signals, workplace
from app.research.attribution import OWN_VOICE, _site_is_own, client_problem
from app.research.claims import ClaimField, CompanyContext, Finding, Outcome, ProposedClaim
from app.research.config import Intelligence
from app.research.dates import dates_in, freshness
from app.research.documents import SourceDocument
from app.research.frames import _without_name, offers_position
from app.research.headcount import MAX_SENTENCE
from app.research.markup import redact
from app.research.personas import ROLE_NOTE, persona_of
from app.research.validate import _CHECKS, _STAFF_URL, Checks, Problem, _benefit, _Claim, _for_own_staff, _hiring, _named, _owner, validate_claim

# Roles whose vacancy says something about lunch, beyond the personas: people who run a kitchen or a reception.
_FOOD_ROLE = re.compile(r"\b(?:\w*k[oö]ch(?:in)?|küchen\w*|kantinen\w*|servicekraft|betriebsgastronomie|cook|chef de|kitchen|catering\w*)\b", re.IGNORECASE)
_OFFICE_ROLE = re.compile(
    r"\b(?:empfangs\w*|receptionist|feel-?good\w*|team-?assisten\w*|team assistant|assisten\w* der geschäfts\w+|executive assistant|sekretär\w*|office[- ](?:assist\w*|admin\w*|coordinat\w*|koordinat\w*|specialist|support|&|und|and)|workplace\w*)\b", re.IGNORECASE)
_HR_ROLE = re.compile(
    r"\b(?:personalsachbearbeit\w*|personalassisten\w*|personalfach\w*|recruiter\w*|recruiting\w*|talent acquisition|hr[- ](?:\w+[- ])?(?:specialist|assist\w*|referent\w*|admin\w*|coordinator|koordinator\w*|partner|werkstudent\w*)|(?:sachbearbeit\w*|referent\w*|mitarbeiter\w*|werkstudent\w*)\s+(?:im |in der )?(?:hr|personal\w*|human resources))\b", re.IGNORECASE)
_FACILITY_ROLE = re.compile(r"\b(?:hausmeister\w*|haustechniker\w*|facility\w*)\b", re.IGNORECASE)
_PERSONA_GROUPS = {"office_workplace": "office", "hr_benefits": "hr", "workplace_facility": "facility", "procurement": "procurement"}
# A cook in a hotel and a caretaker at a cleaning company work for customers. Their vacancies say nothing about the staff.
_TRADES = {
    "food": re.compile(r"\w*(?:hotel|restaurant|gasthof|gasthaus|gastro|catering|caterer|menü|bäckerei|metzgerei|küche|brauhaus|wirtshaus|café)\w*", re.IGNORECASE),
    "facility": re.compile(r"\w*(?:facility|gebäude(?:reinigung|service|dienst|management)|reinigung|hausverwaltung|hausmeister|immobilien)\w*", re.IGNORECASE)}
_SPECULATIVE = re.compile(r"\binitiativ\w*|\bunsolicited\b|\bspeculative\b|\btalent ?pool\b|\bspontanbewerbung\w*", re.IGNORECASE)
_INTERNAL = re.compile(r"\b(?:intern(?:e[nrsm]?)?|internal|(?:unser|eigenes) (?:eigenes )?(?:internes )?(?:team|büro)|für uns selbst|in unserem (?:eigenen )?(?:team|büro)|our own (?:team|office))\b", re.IGNORECASE)
_PLACED = re.compile(r"(?<!keine )(?<!keiner )\b(?:arbeitnehmerüberlassung|direktvermittlung|personalvermittlung|im kundenauftrag|für ein (?:renommiertes |führendes |international\w* )?(?:unternehmen|kundenunternehmen)|on behalf of (?:a|our) client)\b", re.IGNORECASE)
_NO_OPENINGS = re.compile(
    r"\b(?:keine|derzeit nicht|aktuell nicht|no)\s+(?:\w+\s+){0,2}?(?:offenen?|freien?|vakanten?|open|current)?\s*(?:stellen\b|positionen\b|positions\b|vacancies\b|openings\b)", re.IGNORECASE)
_OPENINGS = re.compile(r"(?<![\d.,])(?P<n>\d{1,4})\s+(?:offene|freie|aktuelle|open|current)\s+(?:stellen|positionen|jobs|positions|vacancies)\b", re.IGNORECASE)
_POSTED = re.compile(r"\b(?:veröffentlicht|online seit|eingestellt am|ausgeschrieben|posted|published|date posted|datum)\b[^\n]{0,12}", re.IGNORECASE)
_GROUP_OF = re.compile(r"\b(?:group|gruppe|konzern)\s+(?:comprises|consists of|includes|umfasst|besteht aus|vereint)\b[^.]{0,40}\b(?:companies|unternehmen|gesellschaften|firmen)\b", re.IGNORECASE)
# "Unternehmensbereiche der svt Gruppe", "part of the Muster Group": a page about a group the company belongs to.
_IN_A_GROUP = re.compile(r"\b(?:unternehmensbereiche|gesellschaften|unternehmen|teil|mitglied|tochter\w*|companies|part|member|subsidiar\w*)\s+(?:der|of(?: the)?)\s+(?:[\w\-]+\s+){1,3}?(?:gruppe|unternehmensgruppe|group)\b", re.IGNORECASE)
_PDF = re.compile(r"\.pdf(?:$|[?#])", re.IGNORECASE)
# "45 IT employees", "20 Vertriebsmitarbeiter": one department.
_DEPARTMENT = re.compile(
    r"(?<![\d.,])(?P<n>\d[\d.,]*)\s*\+?\s+(?:\w+\s+){0,2}?(?:(?:IT|R&D|HR|sales|service|support|engineering|production|warehouse|logistics|development|office|administrative|commercial|technical)\s+(?:employees|staff|colleagues|team members)"
    r"|(?:IT|HR|Vertriebs?|Service|Produktions?|Lager|Logistik|Entwicklungs?|Verwaltungs?|Büro|Außendienst|Innendienst|Fertigungs?)-?(?:Mitarbeit|Kolleg|Fachkr)\w+)", re.IGNORECASE)
_SAFETY = re.compile(r"\b(?:gesundheits?|health)\b[-\s]*(?:und|&|and)\s+(?:arbeits)?(?:sicherheit|safety)|\b(?:arbeits)?(?:sicherheits?|safety)\b[-\s]*(?:und|&|and)\s+(?:gesundheit|health)", re.IGNORECASE)
_BENEFITS_OF = re.compile(r"benefits?-(?:of|oem|for-(?!employees|staff))|vorteile-(?:von|der|des)\b", re.IGNORECASE)  # a page that sells something
_PROVIDER_WORDS = re.compile(r"\b(?:\w*geliefert|liefert|liefern|beliefert|delivered|supplied|supplies|delivers)\b", re.IGNORECASE)


def _announced(c: _Claim) -> Problem | None:
    """What the staff will only get later. "You will receive 30 days of leave" is an offer of today."""
    sentence = c.sentence_at((c.start, c.end))
    ahead = [y for y in re.findall(r"(?<![\d.,])20\d\d(?![\d]|[.,]\d)", sentence) if int(y) > c.document.retrieved_at.year]
    if ahead or re.search(r"\bwe (?:will|are going to) (?:\w+ )?(?:open|introduce|launch|build|start|get|set up)\b|\bwe plan\b|\bsoon\b|\bdemnächst\b|\b(?:prüfen|überlegen|diskutieren|planen) wir\b|\bwir (?:prüfen|überlegen|diskutieren|planen)\b|\bwe are considering\b", sentence, re.IGNORECASE):
        return "time", "it is announced or considered, not in place"
    return None


def _meals(c: _Claim) -> Problem | None:
    found = workplace.meal_kind(c.quote)
    if found is None:
        return "meaning", "the quotation does not mention it; missing evidence proves neither a canteen nor its absence"
    kind, start, end = found
    span = (c.start + start, c.start + end)
    if c.detail == "no_canteen" and kind != "no_canteen":
        return "meaning", "the quotation does not say that there is no canteen"
    c.detail, c.value = kind, c.quote[start:end]
    sentence = c.sentence_at(span)
    problem = workplace.not_own_meal(sentence, kind)
    problem = problem or _announced(c)
    if problem:
        return problem
    if kind == "dissatisfaction":
        if not re.search(r"\b(?:mitarbeit\w*|beschäftigt\w*|belegschaft|kolleg\w*|team|betriebsrat|employees|staff|colleagues)\b", sentence, re.IGNORECASE):
            return "meaning", "the sentence does not say that the company's own people are unhappy"
        return _owner(c, span)
    # "Our lunch is delivered by ..." uses the words of a seller.
    return _for_own_staff(c, span, _PROVIDER_WORDS.sub("gibt es", sentence) if kind == "external_provider" else None)


def _signal(c: _Claim) -> Problem | None:
    span = c.value_span() or (c.start, c.end)
    result = signals.check_signal(c.document, span, c.company)
    c.detail = result.type or c.detail
    c.as_of = result.event_date
    c.details |= {k: v for k, v in (
        ("status", result.status), ("event_date", result.event_date), ("date_basis", result.date_basis), ("stated_on", result.stated_on),
        ("topic", result.topic), ("expired", result.expired or None)) if v is not None}
    if result.problem and not result.expired:
        return result.problem
    if result.topic == "takeover":  # the sentence names the other business as well; `signals` has checked who the buyer is
        reason = client_problem(c.document, *span)
        owner = ("entity", reason) if reason else None if _site_is_own(c.document, c.company, c.sentence_at(span)) or not c.document.official else ("entity", "it is about the operator of the website, which is not clearly this company")
    else:
        owner = _owner(c, signals.owner_span(c.document, span) if result.topic == "meals" else span)
    if owner:
        c.details.pop("expired", None)
    return owner or result.problem


def _openings(c: _Claim) -> Problem | None:
    """Vacancies: one title, a number of openings, or the statement that there are none."""
    none, number = _NO_OPENINGS.search(c.quote), _OPENINGS.search(c.quote)
    if none or number and c.value == number["n"]:
        if c.document.kind not in ("careers", "home", "about", "job", "benefits") or not c.document.own_voice:
            return "entity", "the page is not the company's own list of vacancies"
        if number and re.search(r"\b(?:kunden?|mandant\w*|customers?|clients?|unternehmen|companies)\b", c.sentence_at((c.start, c.end)), re.IGNORECASE):
            return "entity", "the openings are those of customers"
        c.detail, c.value = ("no_vacancies", none.group()) if none else ("openings", number["n"])
        hit = none or number
        return _owner(c, (c.start + hit.start(), c.start + hit.end()))
    problem = _hiring(c)
    if problem:
        return problem
    if not offers_position(c.sentence_at((c.start, c.end)), c.document.retrieved_at.year):
        return "meaning", "the sentence does not offer the position"
    if _SPECULATIVE.search(c.value):
        return "meaning", "it invites applications without an open position"
    if c.document.agency and not _INTERNAL.search(c.sentence_at((c.start, c.end))) or c.document.kind == "job" and _PLACED.search(c.document.source.flat):
        return "entity", "the company places staff, so the vacancy may be one of a client"
    c.details["persona"] = persona_of(c.value)
    group = role_group(c.value, c.company)
    c.details |= {"relevant_role": group is not None} | ({"role_group": group} if group else {})
    posted = _posted_on(c.document)
    c.details |= {"posted_on": posted, "date_basis": "posted"} if posted else {"seen_on": c.document.retrieved_at.date().isoformat(), "date_basis": "observed"}
    return None


def role_group(title: str, company: CompanyContext) -> str | None:
    """office, hr, facility, procurement or food, if the vacancy says something about lunch. Otherwise None."""
    group = _PERSONA_GROUPS.get(persona_of(title) or "")
    if group is None:
        group = next((name for name, words in (("hr", _HR_ROLE), ("office", _OFFICE_ROLE), ("facility", _FACILITY_ROLE), ("food", _FOOD_ROLE)) if words.search(title)), None)
    trade = _TRADES.get(group or "")
    return None if trade and trade.search(f"{company.name} {company.legal_name or ''}") else group


def _posted_on(document: SourceDocument) -> str | None:
    if document.kind != "job":
        return None
    if document.published_on:
        return document.published_on
    label = _POSTED.search(document.source.flat)
    dated = dates_in(document.source.flat[label.start(): label.end() + 20]) if label else []
    return dated[0].value if dated and len(dated[0].value) >= 7 else None


def _work_type(c: _Claim) -> Problem | None:
    kinds = [k for k, _, _ in workplace.work_types(c.quote)]
    if not kinds:
        return "meaning", "the quotation does not state a way of working"
    c.detail = c.value = c.detail if c.detail in kinds else kinds[0]
    hit = next(x for x in workplace.work_types(c.quote) if x[0] == c.detail)
    return workplace.check_work_type(c.document, (c.start + hit[1], c.start + hit[2]), c.detail, c.company)


def _site_list(c: _Claim) -> Problem | None:
    problem, kind, towns = workplace.check_site_list(c.document, (c.start, c.end), c.company)
    if kind:
        c.detail = kind
        c.value = "single site" if kind == "single_site" else ", ".join(towns)
        c.details["towns"] = list(towns)
    return problem


def _company_status(c: _Claim) -> Problem | None:
    problem, kind = workplace.check_company_state(c.document, (c.start, c.end), c.company)
    if kind:
        c.detail = c.value = kind
        found = dates_in(c.quote)
        if found:
            c.as_of = c.details["event_date"] = found[0].value
    return problem


def _own_presence(c: _Claim) -> Problem | None:
    """On a page of a third party "we" is somebody else, and a sentence has to name the company. Only an article about
    the company itself may leave the name out."""
    if c.document.own_voice:
        return None
    sentence = c.sentence_at((c.start, c.end))
    if _without_name(sentence, c.company) != sentence:
        return None
    if OWN_VOICE.search(sentence):
        return "entity", "on a page of others, \"we\" is not the company"
    if c.document.kind == "encyclopedia" and _without_name(c.document.title, c.company) != c.document.title:
        return None
    return "entity", "the page is not the company's own, and the sentence does not name it"


def _headcount(c: _Claim) -> Problem | None:
    if len(c.sentence_at((c.start, c.end))) > MAX_SENTENCE:
        return "meaning", "it is a long run of words, not a sentence"
    if any(re.sub(r"\D", "", m["n"]) == re.sub(r"\D", "", c.value) for m in _DEPARTMENT.finditer(c.quote)):
        return "scope", "it counts one department, not the whole staff"
    problem = _CHECKS[ClaimField.EMPLOYEE_COUNT](c)
    if not problem and c.scope == "global" and _GROUP_OF.search(c.document.source.flat) and _without_name(c.quote, c.company) == c.quote:
        return "entity", "the page describes a group of several companies, and the sentence does not say whose staff it is"
    if not problem and c.scope in ("global", "germany") and _IN_A_GROUP.search(c.document.source.flat) and _without_name(c.quote, c.company) == c.quote and not re.search(
            r"\b(?:gruppe|group|holding)\b", f"{c.company.name} {c.company.legal_name or ''}", re.IGNORECASE):
        return "entity", "the page describes the group the company belongs to, and the sentence does not say whose staff it is"
    if not problem and c.scope == "location" and c.site is None and c.document.shared_site and not _named(f"{c.quote} {c.details.get('place_from', '')}", c.company):
        return "entity", "several companies share this website, and the place is no known site of this one"
    return problem


def checks(config: Intelligence) -> Checks:
    def benefit(c: _Claim) -> Problem | None:
        problem = _benefit(c) or _announced(c)
        if not problem and _SAFETY.search(c.sentence_at((c.start, c.end))) and re.search("gesundheit|health", c.value, re.IGNORECASE):
            return "meaning", "it is about safety at work, not a benefit"
        if not problem and _BENEFITS_OF.search(c.document.url):
            return "meaning", "the page is about the benefits of a product"
        if not problem and workplace.meal_kind(c.value):
            return "meaning", "it is a meal arrangement, which belongs to another field"
        c.detail = workplace.benefit_category(c.value, config.benefit_categories)
        return problem

    own = {ClaimField.EMPLOYEE_COUNT: _headcount, ClaimField.MEALS: _meals, ClaimField.BENEFIT: benefit, ClaimField.HIRING: _openings, ClaimField.BUYING_SIGNAL: _signal,
           ClaimField.WORK_TYPE: _work_type, ClaimField.SITE_LIST: _site_list, ClaimField.COMPANY_STATUS: _company_status}

    def guarded(check):
        return lambda c: _own_presence(c) or check(c)

    return {field: guarded(check) for field, check in ({**_CHECKS, **own}).items()}


_OLD = re.compile(r"\bfrom ((?:19|20)\d\d)\b|\((\d{4})\)")


def _only_old(claim: ProposedClaim, finding: Finding, documents: Mapping[str, SourceDocument], company: CompanyContext, method: str, rules: Checks) -> Finding:
    """Judge it again as if the page had been read in the year the text speaks of. If it then passes every check, its
    age was the only fault."""
    year = _OLD.search(finding.reason or "")
    if finding.failed_check != "time" or not year or finding.details.get("expired"):
        return finding
    then = datetime(int(year[1] or year[2]), 12, 31, tzinfo=finding.retrieved_at.tzinfo if finding.retrieved_at else None)
    again = validate_claim(claim, {k: replace(d, retrieved_at=then) for k, d in documents.items()}, company, method=method, checks=rules)
    if not again.supported:
        return finding
    return replace(finding, value=again.value, scope=again.scope, place=again.place, site=again.site, detail=again.detail, as_of=again.as_of or str(then.year),
                   details={**again.details, "expired": True})


def judge(
    claim: ProposedClaim, documents: Mapping[str, SourceDocument], company: CompanyContext, config: Intelligence, *, method: str, rules: Checks | None = None,
) -> Finding:
    """One claim after all checks of Phase 4C, without contact details, with what later phases need in `details`."""
    rules = rules or checks(config)
    finding = validate_claim(claim, documents, company, method=method, checks=rules)
    finding = _only_old(claim, finding, documents, company, method, rules)
    details = dict(finding.details)
    today = (finding.retrieved_at or datetime.now()).date()
    if finding.field is ClaimField.DECISION_MAKER:
        details |= {"persona": persona_of(finding.detail), "note": ROLE_NOTE}
    elif finding.field is ClaimField.BUYING_SIGNAL and finding.detail in signals.TYPES:
        planned = details.get("status") == signals.PLANNED
        event = finding.details.get("event_date")
        details["freshness"] = freshness(event, today, config.signal_validity, planned=planned) if event else freshness(
            details.get("stated_on"), today, config.signal_validity)
        details["relevance"] = config.relevance(finding.detail, details.get("topic"))
    elif finding.field is ClaimField.HIRING:
        moment = details.get("posted_on") or details.get("seen_on")
        details["freshness"] = freshness(moment, today, config.vacancy_validity) if moment else "undated"
    if finding.supported and finding.field in (ClaimField.DECISION_MAKER, ClaimField.EMPLOYEE_COUNT) and not finding.as_of:
        # A press text or a dated PDF says who held a position, or how many people worked there, on the day it was published.
        source = documents.get(claim.source)
        if source and (source.kind == "press" or source.page_starts or _PDF.search(source.url)) and source.published_on and freshness(source.published_on, today, config.validity(finding.field.value)) == "expired":
            details |= {"freshness": "expired", "published_on": source.published_on}
    if details.get("freshness") == "expired":
        details["expired"] = True
    outcome = finding.outcome
    if details.get("expired") and outcome is Outcome.SUPPORTED:
        # Too old for its field although the year alone would pass. Kept as history, never as a current fact.
        finding = replace(finding, outcome=Outcome.REJECTED, failed_check="time", reason=f"it has expired ({finding.as_of or details.get('stated_on') or details.get('posted_on') or details.get('published_on')})")
    return replace(finding, value=redact(finding.value), quotation=redact(finding.quotation), details=details)


def is_staff_page(document: SourceDocument) -> bool:
    return not _BENEFITS_OF.search(document.url) and (document.kind in ("careers", "benefits", "job") or _STAFF_URL.search(document.url) is not None)
