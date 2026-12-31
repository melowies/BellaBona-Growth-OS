"""What a message may say about a company: facts a person accepted, and the address its imprint proves. Nothing else."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from app.db.models import Company
from app.db.models.enums import VerificationStatus
from app.modules.acceptance.service import accepted_facts
from app.modules.outreach.config import OutreachConfig, Words
from app.research import fact_words as say
from app.research.decisions import Decision
from app.research.display import plain_text, web_link
from app.research.facts import SITE_HEADCOUNT, VERIFIED

CONTACT = "decision_maker"
_NEWS = ("buying_signal", "hiring")
_BY_VALUE = ("benefit", "meals", "buying_signal", "work_type")
_ABOUT = re.compile(r"\b(?:rund|circa|ca\.?|etwa|ungefähr|knapp|fast|around|about|approximately)\s*$", re.I)
_MORE = re.compile(r"(?:\b(?:über|mehr als|over|more than|mindestens)\s*|)$", re.I)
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


def short_name(name: str) -> str:
    """"MATHEMA GmbH" is "MATHEMA" in a letter."""
    return _LEGAL.sub("", name.strip()).rstrip(" ,&") or name.strip()


def _people(note: Mapping[str, object], words: Words) -> str | None:
    """The number as the source states it. An estimate or a range is never written to anybody."""
    number = str(note.get("value") or "").strip()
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
    words = {
        "benefit": lambda: config.benefit_words.get(raw), SITE_HEADCOUNT: lambda: _people(note, config.words), "employee_count": lambda: _people(note, config.words),
        CONTACT: lambda: plain_text(raw), "location": lambda: town,
    }.get(field, lambda: "-")()
    if not words or (field != CONTACT and kind not in config.fact_texts and field not in config.fact_texts):
        return None
    url = _address(note.get("url"))
    return CompanyFact(
        id=f"d:{d.key}", kind=kind, label=say.FIELDS.get(field, say.capital(say.words(field))), shown=plain_text(str(note.get("text") or raw)), words="" if words == "-" else words,
        quotation=plain_text(str(note.get("quotation") or "")), url=url, basis=f"Accepted by {plain_text(d.by)} on {say.day(d.on)}", town=town,
        own_site=bool(url) and _host(url) == _host(company.website), title=plain_text(str(note.get("title") or "")), persona=str(note.get("persona") or ""))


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
                own_site=_host(proof.source_url) == _host(company.website)))
    return facts


def contact_for(facts: Iterable[CompanyFact], persona: str) -> CompanyFact | None:
    """Somebody is only addressed by name in a message for their own role."""
    return next((f for f in facts if f.kind == CONTACT and f.persona == persona), None)


def suggested_persona(facts: Iterable[CompanyFact], config: OutreachConfig) -> str:
    return next((f.persona for f in facts if f.kind == CONTACT and f.persona in config.personas), config.default_persona)
