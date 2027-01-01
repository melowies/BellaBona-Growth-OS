"""What a message may say about a company: facts a person accepted, and the address its imprint proves. Nothing else.
Only on an explicit request, a draft may also use proposed facts that carry a quotation and the address of its source.
They are marked as not confirmed, and approving the message stays the decision of a person."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.db.models import Company
from app.db.models.enums import VerificationStatus
from app.modules.acceptance.service import accepted_facts
from app.modules.outreach.config import OutreachConfig, Words
from app.research.scoring import other_region
from app.research import fact_words as say
from app.research.decisions import Decision, decisions_of, fact_key
from app.research.display import plain_text, web_link
from app.research.facts import AGEING, CURRENT, ESTIMATED, SITE_HEADCOUNT, UNCERTAIN, UNDATED_LIVE, UPCOMING, VERIFIED

CONTACT = "decision_maker"
_NEWS = ("buying_signal", "hiring")
PROPOSED = "Proposed from a cited source, not confirmed by a person"
_PROPOSABLE = ("benefit", "meals", "buying_signal", "hiring", "work_type", SITE_HEADCOUNT, CONTACT)
_USABLE_STATES = (CURRENT, AGEING, UNDATED_LIVE, UPCOMING, ESTIMATED)
_BY_VALUE = ("benefit", "meals", "buying_signal", "work_type")
_ABOUT = re.compile(r"\b(?:rund|circa|ca\.?|etwa|ungefähr|knapp|fast|around|about|approximately)\s*$", re.I)
_MORE = re.compile(r"(?:\b(?:über|mehr als|over|more than|mindestens)\s*|)$", re.I)
# A signal whose quotation is a ground-breaking says that building started, not that anything is finished.
_GROUNDBREAKING = re.compile(r"(?i)\bspatenstich|\bbaubeginn|\bground[- ]?breaking")
_LEGAL = re.compile(r"\s+(?:(?:gGmbH|GmbH|AG|SE|UG|KG|OHG|e\.\s?K\.|eG|e\.\s?V\.|mbH|KGaA|PartG|LLP|Ltd\.?)(?:\s*\(haftungsbeschränkt\))?(?:\s*&\s*Co\.?\s*(?:KGaA|KG|OHG)?)?)(?:\s+(?:KG|mbB))?$")


@dataclass(frozen=True)
class CompanyFact:
    id: str  # stays the same while the fact is accepted, so a withdrawn fact is noticed in every draft
    kind: str  # "benefit:childcare", "site_headcount"
    label: str  # English, for the page
    shown: str
    words: str  # in the language of the message
    quotation: str
    url: str | None
    basis: str
    town: str = ""
    own_site: bool = False
    title: str = ""
    persona: str = ""

    def is_a(self, kinds: Iterable[str]) -> bool:
        return any(self.kind == k or self.kind.startswith(k + ":") for k in kinds)

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def _address(url: object) -> str | None:
    return (web_link(url) or {}).get("href")


def _host(url: object) -> str:
    return (urlsplit(str(url or "")).hostname or "").removeprefix("www.")


def _is_own(url: object, website: object) -> bool:
    """Also a career page on a subdomain of the company's website."""
    own = _host(website)
    return bool(own) and (_host(url) == own or _host(url).endswith(f".{own}"))


def short_name(name: str) -> str:
    """"MATHEMA GmbH" is "MATHEMA" in a letter."""
    return _LEGAL.sub("", name.strip()).rstrip(" ,&") or name.strip()


_GENDER = re.compile(r"(?i)\s*[(\[]\s*(?:[mwfdxu](?:\s*[|/,]\s*[mwfdxu*])+|all genders|gn|human)\s*[)\]]|(?<=\w)[:*]in(?:nen)?\b|/-?in\b|\s+[mwf]/[wmf]/d\b|\(senior-?\)")
# Not a title that reads well in a letter: a training place, a student job, a whole sentence of an advertisement, or a
# vacancy in HR itself, which is awkward to raise with the person who fills it.
_NOT_A_ROLE = re.compile(r"(?i)ausbildung|azubi|auszubildend|praktik|werkstudent|student|aushilfe|minijob|initiativ|quereinsteiger|\b(?:dann|wir|dich|deine?|beginne|bewirb|gesucht|oder)\b|personal|recruit|\bhr\b|[0-9!?:]|[|]")


def role_title(value: str) -> str:
    """The title of an open position as it can be named in a message, or nothing."""
    title = " ".join(_GENDER.sub(" ", plain_text(value)).split()).strip(" -–,*")
    return title if 5 <= len(title) <= 45 and not _NOT_A_ROLE.search(title) else ""


def _benefit(raw: str, quotation: str, config: OutreachConfig) -> str | None:
    """The word for a benefit. "Snacks" is not said of a company whose quotation names only drinks and fruit."""
    if raw == "drinks_snacks" and re.search(r"(?i)obst|fruit", quotation) and not re.search(r"(?i)snack|süß|sweets|müsli|riegel", quotation):
        raw = "drinks_fruit"
    return config.benefit_words.get(raw)


def _people(note: Mapping[str, object], words: Words) -> str | None:
    """The number as the source states it. An estimate is never written to anybody, and of a range only the one number that
    the quotation itself names: "150-200" from "mehr als 150 Mitarbeiter" is "mehr als 150"."""
    number = str(note.get("value") or "").strip()
    if note.get("label") == VERIFIED and (span := re.fullmatch(r"(\d+)-(\d+)", number)):
        named = {n for q in re.findall(r"(?<![\d.,])\d+(?:[.,]\d{3})*(?![\d])", str(note.get("quotation") or "")) if int(span[1]) <= int(n := re.sub(r"[.,]", "", q)) <= int(span[2])}
        number = named.pop() if len(named) == 1 else ""
    if note.get("derived") or note.get("label") not in (None, VERIFIED) or not number.isdigit() or int(number) < 2:
        return None
    grouped = f"{int(number):,}"
    quote = str(note.get("quotation") or "")
    at = re.search(rf"(?<!\d)(?:{number}|{grouped.replace(',', '[.,]')})(?!\d)", quote)
    if at is None:
        return None
    before = quote[: at.start()]
    prefix = words.about if _ABOUT.search(before) else words.more_than if (m := _MORE.search(before)) and m.group() else ""
    return f"{prefix} {grouped.replace(',', words.thousands)}".strip()


def _accepted(d: Decision, company: Company, config: OutreachConfig, today: date) -> CompanyFact | None:
    note, field = d.note, str(d.note["field"])
    raw = str(note.get("value") or "")
    town = str(note.get("town") or (note.get("site") or {}).get("town") or company.city or "")
    town = config.words.towns.get(town, town)
    kind = f"{field}:{raw}" if field in _BY_VALUE else field
    if field in _NEWS:
        since = str(note.get("stated_on") or d.on)
        # "2026" and "2026-03" are read as their first day, so an imprecise date counts as older, never as newer.
        if (since + {4: "-01-01", 7: "-01"}.get(len(since), ""))[:10] < (today - timedelta(days=config.max_news_age_days)).isoformat():
            return None
    if field == "hiring" and str(note.get("text") or "").startswith("No vacancies"):
        return None
    if field == "hiring" and (title := role_title(raw)):
        kind = "hiring:role"
    if kind in ("buying_signal:expansion", "buying_signal:new_site") and _GROUNDBREAKING.search(str(note.get("quotation") or "")):
        kind = "buying_signal:construction_start"
    words = {
        "hiring": lambda: role_title(raw) or "-",
        "benefit": lambda: _benefit(raw, str(note.get("quotation") or ""), config), SITE_HEADCOUNT: lambda: _people(note, config.words), "employee_count": lambda: _people(note, config.words),
        CONTACT: lambda: plain_text(raw), "location": lambda: town,
    }.get(field, lambda: "-")()
    if not words or (field != CONTACT and kind not in config.fact_texts and field not in config.fact_texts):
        return None
    url = _address(note.get("url"))
    shown = f"Construction started: new building in {town}" if kind == "buying_signal:construction_start" else plain_text(str(note.get("text") or raw))
    return CompanyFact(
        id=f"d:{d.key}", kind=kind, label=say.FIELDS.get(field, say.capital(say.words(field))), shown=shown, words="" if words == "-" else words,
        quotation=plain_text(str(note.get("quotation") or "")), url=url, basis=f"Accepted by {plain_text(d.by)} on {say.day(d.on)}", town=town,
        own_site=_is_own(url, company.website), title=plain_text(str(note.get("title") or "")), persona=str(note.get("persona") or ""))


def company_facts(session: Session, company: Company, config: OutreachConfig, today: date | None = None) -> list[CompanyFact]:
    today = today or date.today()
    facts = [f for d in accepted_facts(session, company) if (f := _accepted(d, company, config, today))]
    if not any(f.kind == "location" for f in facts):
        proof = next((e for e in company.research_evidence if e.field_name == "address" and e.verification_status is VerificationStatus.VERIFIED and _address(e.source_url)), None)
        if proof is not None and company.city and company.city != "Unknown":
            town = config.words.towns.get(company.city, company.city)
            facts.append(CompanyFact(
                id=f"e:{proof.id}", kind="location", label="Address", shown=" ".join(filter(None, (company.street, company.postal_code, company.city))), words=town,
                quotation=plain_text(proof.excerpt or ""), url=_address(proof.source_url), basis="Verified in the company record", town=town,
                own_site=_is_own(proof.source_url, company.website)))
    return facts


def proposed_facts(
    session: Session, company: Company, config: OutreachConfig, found: Iterable[Mapping], doubtful: Iterable[int] = (), today: date | None = None,
) -> list[CompanyFact]:
    """Facts of the research that nobody decided about yet. A fact a person accepted or rejected never returns here, and a
    statement that may be about another company or site is left out."""
    return proposable(company, config, found, decided={d.key for d in decisions_of(session, company)}, doubtful=doubtful, today=today)


def proposable(
    company: Company, config: OutreachConfig, found: Iterable[Mapping], *, decided: set[str] = frozenset(), doubtful: Iterable[int] = (),
    today: date | None = None,
) -> list[CompanyFact]:
    """The same without a database: of `company` only city and website are read."""
    today = today or date.today()
    doubtful, out = set(doubtful), []
    excluded = config.excluded_research.get(_host(company.website), ())
    for fact in found:
        d = fact["details"]
        if fact["field"] not in _PROPOSABLE or say.is_unknown(fact) or fact["state"] not in _USABLE_STATES or d.get("label") == UNCERTAIN or fact_key(fact) in decided:
            continue
        vacancy = fact["field"] == "hiring" or (fact["field"] == "buying_signal" and fact["value"] == "relevant_vacancy")
        if vacancy and other_region([str(i.get("quotation") or "") for i in d.get("evidence") or () if i["role"] == "supports"]):
            continue  # a job for another region says nothing about this site
        item = next((i for i in d.get("evidence") or () if i["role"] == "supports" and i.get("quotation") and web_link(i.get("url"))
                     and (i.get("live") or int(i["id"]) not in doubtful)), None)
        if item is None:
            continue
        key = hashlib.sha256(f"{fact['field']}|{fact['value']}|{item['url']}|{item['quotation']}".encode()).hexdigest()[:20]
        note = {
            "key": key, "field": fact["field"], "value": fact["value"], "text": say.value(fact, {}), "label": d.get("label"), "derived": False,
            "stated_on": item.get("date") if item.get("date_basis") in ("text", "published", "posted") else None, "title": d.get("title"),
            "persona": d.get("persona"), "town": d.get("town"), "site": d.get("site"), "quotation": item["quotation"], "url": item["url"]}
        if (made := _accepted(Decision(0, False, "", today.isoformat(), note), company, config, today)) and not made.is_a(excluded):
            out.append(replace(made, id=f"p:{key}", basis=PROPOSED))
    return out


def contact_for(facts: Iterable[CompanyFact], persona: str) -> CompanyFact | None:
    """Somebody is only addressed by name in a message for their own role."""
    # The public copy holds "[name removed]" for a person: nobody is greeted by that.
    return next((f for f in facts if f.kind == CONTACT and f.persona == persona and "removed]" not in f.words), None)


def suggested_persona(facts: Iterable[CompanyFact], config: OutreachConfig) -> str:
    """Of the people who are known, the one whose role is closest to lunch: the order of the personas in the configuration."""
    found = {f.persona for f in facts if f.kind == CONTACT}
    return next((p for p in config.personas if p in found), config.default_persona)
