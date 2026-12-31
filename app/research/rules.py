"""Proposals without the model: what the wording of a page shows by rule. They pass the same checks as the model's claims."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping

from app.discovery.website import extract_address, extract_legal_name
from app.research import signals, workplace
from app.research.attribution import JOB_AD, is_own_mention, organisations
from app.research.claims import ClaimField, CompanyContext, Finding, Outcome, ProposedClaim
from app.research.config import Intelligence
from app.research.documents import SourceDocument
from app.research.extended import _NO_OPENINGS, _OPENINGS, is_staff_page
from app.research.headcount import _FIGURES_HEADING, _places, antecedent, labelled_above, mentions, stated_scope
from app.research.roles import titled_people
from app.research.text import clean

RULE = "deterministic"
MAX_PER_FIELD = 25  # per page
_MAX_SENTENCE = 550
_ITEM = re.compile(r"^[\s•·*✓✔–\-]+|[\s.;]+$")


def propose(key: str, document: SourceDocument, company: CompanyContext, config: Intelligence) -> list[ProposedClaim]:
    counts: dict[ClaimField, int] = {}
    out = []
    for field, value, quotation, extra in _all(document, company, config):
        counts[field] = counts.get(field, 0) + 1
        if counts[field] <= MAX_PER_FIELD and quotation.strip() and len(quotation) <= _MAX_SENTENCE:
            out.append(ProposedClaim(source=key, quotation=quotation, field=field, value=value, entity=company.name, confidence="low",
                                     **{"scope": "none", "place": None, "detail": None, "as_of": None, **extra}))
    return out


def _all(document: SourceDocument, company: CompanyContext, config: Intelligence) -> Iterator[tuple[ClaimField, str, str, dict[str, object]]]:
    source = document.source
    if document.kind == "imprint" and document.own_voice:
        legal = extract_legal_name(document.text)
        if legal:
            line = next((x.strip() for x in source.text.split("\n") if x.strip().endswith(legal)), "")
            if re.fullmatch(r"(?:[\w&.\-]+ ){1,3}", line.removesuffix(legal)):  # "svt Musterbau GmbH": the brand in lower case belongs to it
                legal = line
            yield ClaimField.LEGAL_NAME, legal, legal, {}
        address = extract_address(document.text)
        if address:
            street, postcode, town = (clean(x or "") for x in address)
            span = re.search(rf"{re.escape(street)}[\s,]*(?:D-)?{re.escape(postcode)} {re.escape(town)}", source.flat) if street and postcode else None
            if span:
                yield ClaimField.LOCATION, span.group(), span.group(), {"place": town}
    yield from _headcounts(document, company)
    for person in titled_people(document):
        yield ClaimField.DECISION_MAKER, person.name, source.text[person.start: person.end], {"detail": person.title}
    if document.kind == "job" and document.own_voice:
        title = next((line for line in (document.title, *source.text.split("\n")[:15]) if JOB_AD.search(line) and len(line) <= 120), None)
        if title and source.find(clean(title)):
            yield ClaimField.HIRING, job_title(clean(title)), clean(title), {}
    categories = {name: workplace.category_pattern(words) for name, words in config.benefit_categories.items()} if is_staff_page(document) else {}
    seen: set[str] = set()
    at = 0
    while at < len(source.text):
        start, end = source.sentence(at, at + 1)
        at = max(end, at) + 1
        sentence = source.flat[start:end]
        if not 6 <= len(sentence) <= _MAX_SENTENCE or sentence in seen:
            continue
        seen.add(sentence)
        yield from _facts(document, sentence, categories)


def _facts(document: SourceDocument, sentence: str, categories: Mapping[str, re.Pattern[str]]) -> Iterator[tuple[ClaimField, str, str, dict[str, object]]]:
    meal = workplace.meal_kind(sentence)
    if meal:
        yield ClaimField.MEALS, sentence[meal[1]: meal[2]], sentence, {"detail": meal[0]}
    for kind, start, end in signals.signal_types(sentence)[:1]:
        yield ClaimField.BUYING_SIGNAL, sentence[start:end], sentence, {"detail": kind}
    for kind, _, _ in workplace.work_types(sentence):
        yield ClaimField.WORK_TYPE, kind, sentence, {"detail": kind}
    if workplace.site_list(sentence):
        yield ClaimField.SITE_LIST, "sites", sentence, {}
    if workplace.company_state(sentence):
        yield ClaimField.COMPANY_STATUS, "state", sentence, {}
    for pattern in categories.values():
        hit = pattern.search(sentence)
        if hit:
            item = _ITEM.sub("", sentence)
            yield ClaimField.BENEFIT, item if len(item) <= 80 else hit.group(), sentence, {}
    if document.kind in ("careers", "home") and document.own_voice:
        if JOB_AD.search(sentence) and len(sentence) <= 160:
            yield ClaimField.HIRING, job_title(sentence), sentence, {}
        number = _OPENINGS.search(sentence)
        if number:
            yield ClaimField.HIRING, number["n"], sentence, {}
        elif _NO_OPENINGS.search(sentence):
            yield ClaimField.HIRING, "none", sentence, {}


def job_title(line: str) -> str:
    """"Buchhalter (m/w/d) in Musterstadt" is the position "Buchhalter (m/w/d)"."""
    marked = JOB_AD.search(line)
    return line[: marked.end()].strip(" -–•·") if marked else line


def _headcounts(document: SourceDocument, company: CompanyContext) -> Iterator[tuple[ClaimField, str, str, dict[str, object]]]:
    source = document.source
    end = 0
    start = 0
    for mention in mentions(source.flat):
        if end - start > _MAX_SENTENCE and mention.start < end:
            continue  # still inside the same endless line
        start, end = source.sentence(mention.start, mention.end)
        if end - start > _MAX_SENTENCE:
            continue
        extra: dict[str, object] = {"scope": stated_scope(source, mention)}
        heading = source.line_before(mention.start)
        towns = _places(heading) if _FIGURES_HEADING.search(heading) else []
        if len(towns) == 1:  # "Zahlen und Fakten zum Standort Musterstadt": the quotation has to show the place
            top = source.flat.rfind(heading, 0, mention.start)
            if 0 <= top and mention.end - top <= 200:
                start, extra = top, {"scope": "site", "place": towns[0]}
        meant = antecedent(document, mention, company)
        if meant and (meant.start < 0 or mention.end - meant.start <= 400):
            start, extra = meant.start if 0 <= meant.start < start else start, {"scope": "site", "place": meant.town}
        yield ClaimField.EMPLOYEE_COUNT, str(mention.value), source.flat[start:end].strip(), extra
    for mention in labelled_above(source.text):
        start = source.text.rfind("\n", 0, source.text.rfind("\n", 0, mention.start)) + 1
        end = source.text.find("\n", mention.end)
        yield ClaimField.EMPLOYEE_COUNT, str(mention.value), source.text[start: end if end >= 0 else None], {"scope": "company"}


def machine_readable(document: SourceDocument, company: CompanyContext) -> list[Finding]:
    """`numberOfEmployees` from JSON-LD. A hint only: nobody sees when such markup was last maintained."""
    if not document.structured_data or not document.official:
        return []
    try:
        objects = json.loads(document.structured_data)
    except ValueError:
        return []
    found = []
    for item in objects if isinstance(objects, list) else [objects]:
        stated = item.get("numberOfEmployees") if isinstance(item, dict) else None
        if stated is None:
            continue
        numbers = [stated.get(k) for k in ("value", "minValue", "maxValue")] if isinstance(stated, dict) else [stated, None, None]
        value, low, high = (int(str(n)) if re.fullmatch(r"\d{1,7}", str(n)) else None for n in numbers)
        text = str(value) if value is not None else f"{low}-{high}" if low is not None and high is not None else None
        name = str(item.get("name") or item.get("legalName") or "")
        own = is_own_mention(name, company) or any(is_own_mention(o[2], company) for o in organisations(name))
        if text is None:
            continue
        found.append(Finding(
            field=ClaimField.EMPLOYEE_COUNT, value=text, quotation=json.dumps({"name": name, "numberOfEmployees": stated}, ensure_ascii=False), source_url=document.url,
            retrieved_at=document.retrieved_at, entity=name, method=RULE, outcome=Outcome.SUPPORTED if own else Outcome.REJECTED, scope="unspecified",
            failed_check=None if own else "entity", reason=None if own else "the markup does not name the company", confidence="low",
            details={"machine_readable": True, "freshness": "undated", "min": low, "max": high}))
    return found
