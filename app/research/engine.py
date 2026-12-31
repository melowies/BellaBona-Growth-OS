"""Runs three extractions on the same documents: the existing rules, the local model, and both together.

Company, sites and documents are inputs, so nothing here depends on a city. Nothing is stored either: the caller
receives findings and decides where they go.

  deterministic  what the existing website check reads today, with its own rules (the baseline)
  ai             the model's claims after validation
  combined       claims of both, all judged by the same validators
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.ai import AIError, AIInputTooLongError, AIInvalidOutputError, AIProvider, AITimeoutError, GenerationMetrics
from app.discovery.classify import industry_from_website
from app.discovery.config import DiscoveryConfig
from app.discovery.employees import NO_HEADCOUNT, classify_scope
from app.discovery.normalize import name_similarity, tokens
from app.discovery.website import employee_statements, extract_address, extract_legal_name
from app.research.attribution import same_town
from app.research.claims import (
    PILOT_FIELDS, ClaimField, CompanyContext, Finding, Outcome, ProposedClaim, SourceExcerpt, build_request,
)
from app.research.documents import SourceDocument, order_documents, select_passages
from app.research.headcount import mentions, stated_scope
from app.research.people import looks_like_person
from app.research.roles import with_title_of_page
from app.research.text import clean
from app.research.validate import validate_claim

DETERMINISTIC, AI = "deterministic", "ai"
# About 3,500 tokens of page text. With instructions, schema and answer this fits a context of 8,192 tokens.
BATCH_CHARS = 9_000
PAGE_CHARS = 6_000
MAX_OUTPUT_TOKENS = 2_400


@dataclass
class AIRun:
    findings: list[Finding] = field(default_factory=list)
    metrics: list[GenerationMetrics] = field(default_factory=list)  # one per successful request
    errors: list[tuple[str, str]] = field(default_factory=list)  # (error code, message)


@dataclass
class ResearchResult:
    company: CompanyContext
    documents: list[SourceDocument]
    deterministic: list[Finding]
    ai: AIRun
    combined: list[Finding]

    def unknown_fields(self, findings: Iterable[Finding]) -> list[ClaimField]:
        """Fields without a supported finding. Unknown means not stated on the pages read, never "no"."""
        known = {f.field for f in findings if f.supported}
        return [f for f in PILOT_FIELDS if f not in known]


# ------------------------------------------------------------------ deterministic
def run_deterministic(
    company: CompanyContext, documents: Sequence[SourceDocument], discovery: DiscoveryConfig
) -> list[Finding]:
    """The wording rules of the website check (app/discovery/website.py) alone, on the supplied documents: the baseline
    of Phase 4A. The website check itself also asks app/discovery/ownership.py since Phase 4C."""
    found: list[Finding] = []

    def add(kind: ClaimField, document: SourceDocument, value: str, quotation: str, reason: str | None = None, **extra) -> None:
        found.append(Finding(
            field=kind, value=value, quotation=quotation, source_url=document.url, retrieved_at=document.retrieved_at,
            entity=company.name, method=DETERMINISTIC, outcome=Outcome.REJECTED if reason else Outcome.SUPPORTED,
            reason=reason, failed_check="entity" if reason else None, confidence="low", **extra))

    ordered = order_documents(documents)
    own_names: tuple[str | None, ...] = (company.name, company.legal_name, company.website.split("//")[-1].split("/")[0])
    imprint = next((d for d in ordered if d.kind == "imprint"), None)
    legal_source = imprint or next((d for d in ordered if d.kind == "home"), None)
    if legal_source:
        legal = extract_legal_name(legal_source.text)
        if legal and name_similarity(legal, company.name) >= 0.5:
            add(ClaimField.LEGAL_NAME, legal_source, legal, legal)
            own_names += (legal,)
    if imprint:
        address = extract_address(imprint.text)
        if address:
            street, postcode, city = address
            add(ClaimField.LOCATION, imprint, f"{street}, {postcode} {city}", f"{street}, {postcode} {city}", place=city)
    home = next((d for d in ordered if d.kind == "home"), None)
    if home and (home.title or home.description):
        meta = " ".join(x for x in (home.title, home.description) if x)
        industry, _ = industry_from_website(meta, discovery)
        if industry:
            add(ClaimField.INDUSTRY, home, industry, meta[:300])

    for document in ordered:
        foreign = False
        for count, snippet, reason in employee_statements(document.text, own_names):
            if reason is None and foreign:
                continue
            add(ClaimField.EMPLOYEE_COUNT, document, str(count), snippet, reason, scope=classify_scope(snippet))
            if reason is None:
                return found  # the existing check keeps the first usable statement
            foreign = foreign or reason not in NO_HEADCOUNT
    return found


def deterministic_claims(
    company: CompanyContext, documents: dict[str, SourceDocument], baseline: Iterable[Finding]
) -> list[ProposedClaim]:
    """The rule-based candidates as claims with full-sentence quotations, so the validators can judge them too."""
    claims: list[ProposedClaim] = []

    def propose(key: str, kind: ClaimField, value: str, quotation: str, **extra) -> None:
        claims.append(ProposedClaim(
            source=key, quotation=quotation, field=kind, value=value, entity=company.name, confidence="low",
            **{"scope": "none", "place": None, "detail": None, "as_of": None, **extra}))

    by_url = {d.url: k for k, d in documents.items()}
    for finding in baseline:
        key = by_url[finding.source_url]
        if finding.field is ClaimField.LEGAL_NAME:
            propose(key, finding.field, finding.value, finding.quotation)
        elif finding.field is ClaimField.LOCATION:
            source = documents[key].source
            street, _, town = finding.value.partition(", ")
            span = re.search(rf"{re.escape(clean(street))}[\s,]*(?:D-)?{re.escape(clean(town))}", source.flat)
            if span:
                propose(key, finding.field, clean(town), span.group(), place=clean(finding.place or ""))
    for key, document in documents.items():
        source = document.source
        readable = {count for count, _, _ in employee_statements(document.text)}
        for mention in mentions(source.flat):
            if mention.value not in readable:
                continue
            start, end = source.sentence(mention.start, mention.end)
            sentence = source.flat[start:end].strip()
            propose(key, ClaimField.EMPLOYEE_COUNT, str(mention.value), sentence, scope=stated_scope(source, mention))
    return claims


# ------------------------------------------------------------------ AI
# The request marks a page as "[BEGIN SOURCE S3 72a7a5018885]", and some answers copy the marker with the id.
_COPIED_ID = re.compile(r"\s*\[?\s*(?:BEGIN SOURCE\s+)?(S\d+)(?:\s+[0-9a-f]{12})?\s*\]?\s*")
_TITLE_LABEL = re.compile(r"\b(?:[\w\-]*geschäftsführ(?:er|erin|erinnen|ung)|geschäftsleitung|vorstand|inhaber(?:in)?|CEO|managing directors?)\b(?=\s*:|\s*\n)", re.IGNORECASE)
_SHOWN_WITH_NAME = 160  # characters between a name and its title when a quotation is completed


def prepare_claims(claims: Iterable[ProposedClaim], documents: Mapping[str, SourceDocument]) -> list[ProposedClaim]:
    """Undo slips of form before the claims are judged. Nothing is taken from outside the named page, and every claim
    still has to pass all checks with the quotation it ends up with."""
    out = []
    for claim in claims:
        copied = _COPIED_ID.fullmatch(claim.source)
        update = {"source": copied.group(1)} if copied else {}
        if claim.field is ClaimField.BUYING_SIGNAL and (claim.detail or "").lower() in ("relocation", "move", "umzug"):
            update["detail"] = "new_site"
        out.append(claim.model_copy(update=update) if update else claim)
    return [_complete_person(c, documents.get(c.source)) if c.field is ClaimField.DECISION_MAKER else c for c in _one_person_each(out)]


def _complete_person(claim: ProposedClaim, document: SourceDocument | None) -> ProposedClaim:
    """"Anna Muster (Sprecherin)" is the name Anna Muster. A quotation of the name alone is extended to the title that
    the page shows next to it, so that the stored quotation proves the claim."""
    if document is None:
        return claim
    title = clean(claim.detail or "").replace("\n", " ").strip()
    name = re.sub(r"\s*\([^)]*\)\s*$", "", claim.value).strip()
    if title:
        name = re.sub(rf"\s*[,|–-]\s*{re.escape(title)}\b.*$", "", name, flags=re.IGNORECASE)
    if not looks_like_person(name):
        return claim
    claim = claim.model_copy(update={"value": name})
    flat = document.source.flat
    if not title:
        labels = {m.group() for m in _TITLE_LABEL.finditer(clean(claim.quotation))}
        return claim.model_copy(update={"detail": labels.pop()}) if len(labels) == 1 else claim
    if re.search(re.escape(title), clean(claim.quotation).replace("\n", " "), re.IGNORECASE):
        return claim
    # Only where the page gives exactly one passage. Two could mean two roles, and code cannot choose between them.
    passages = set()
    for n in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", flat):
        for t in re.finditer(rf"(?<!\w){re.escape(title)}(?:in|innen|nen)?(?!\w)", flat[max(0, n.start() - _SHOWN_WITH_NAME): n.end() + _SHOWN_WITH_NAME], re.IGNORECASE):
            at = max(0, n.start() - _SHOWN_WITH_NAME)
            passages.add((min(n.start(), at + t.start()), max(n.end(), at + t.end())))
    if len(passages) != 1 or not document.source.find(claim.quotation):
        # The title may be the model's own wording ("member of the board" for "Vorstand: ...").
        return with_title_of_page(claim, document) if not passages else claim
    start, end = passages.pop()
    return claim.model_copy(update={"quotation": document.source.text[start:end]})


def _one_person_each(claims: Iterable[ProposedClaim]) -> list[ProposedClaim]:
    """"Anna Muster, Jan Beispiel" in one claim are two people. Each is then judged alone."""
    out: list[ProposedClaim] = []
    for claim in claims:
        names = re.split(r"\s*(?:,|;|\bund\b|\band\b|&)\s*", claim.value) if claim.field is ClaimField.DECISION_MAKER else []
        if len(names) > 1 and all(looks_like_person(n) for n in names):
            out += [claim.model_copy(update={"value": n}) for n in names]
        else:
            out.append(claim)
    return out


def _batches(documents: dict[str, SourceDocument], batch_chars: int, page_chars: int) -> list[list[SourceExcerpt]]:
    batches: list[list[SourceExcerpt]] = []
    used = batch_chars
    for key, document in documents.items():
        text = select_passages(document, min(page_chars, batch_chars))
        if not text.strip():
            continue
        if used + len(text) > batch_chars:
            batches.append([])
            used = 0
        batches[-1].append(SourceExcerpt(key, document, text))
        used += len(text)
    return batches


def _halves(batch: list[SourceExcerpt]) -> list[list[SourceExcerpt]]:
    if len(batch) > 1:
        middle = len(batch) // 2
        return [batch[:middle], batch[middle:]]
    lines = batch[0].text.split("\n")
    middle = len(lines) // 2
    parts = ["\n".join(lines[:middle]), "\n".join(lines[middle:])]
    return [[replace(batch[0], text=p)] for p in parts if p.strip()] if middle else []


def run_ai(
    company: CompanyContext, documents: dict[str, SourceDocument], provider: AIProvider, *,
    batch_chars: int = BATCH_CHARS, page_chars: int = PAGE_CHARS,
) -> AIRun:
    """Ask the model about every page. A failed request loses that batch, never the run."""
    run = AIRun()
    queue = [(batch, 0) for batch in _batches(documents, batch_chars, page_chars)]
    while queue:
        batch, depth = queue.pop(0)
        try:
            answer = provider.generate(build_request(company, batch, max_output_tokens=MAX_OUTPUT_TOKENS))
        except (AIInputTooLongError, AIInvalidOutputError) as exc:
            # Too much text, or more facts than fit into one answer: ask about half as much, at most twice.
            halves = _halves(batch) if depth < 2 else []
            if halves:
                queue = [(half, depth + 1) for half in halves] + queue
            run.errors.append((exc.code, exc.message))
            continue
        except AITimeoutError as exc:
            run.errors.append((exc.code, exc.message))
            continue
        except AIError as exc:  # runtime down, model missing or disabled: the next batch would fail as well
            run.errors.append((exc.code, exc.message))
            break
        run.metrics.append(answer.metrics)
        # Only the sources of this request are valid, so a claim cannot point at a page the model did not see.
        shown = {e.key: e.document for e in batch}
        run.findings += [validate_claim(claim, shown, company, method=AI) for claim in prepare_claims(answer.value.claims, shown)]
    run.findings = merge(run.findings)
    return run


# ------------------------------------------------------------------ combination
def _identity(finding: Finding) -> tuple:
    if finding.field is ClaimField.EMPLOYEE_COUNT:
        return finding.field, finding.value, finding.scope, " ".join(tokens(finding.place))
    if finding.field is ClaimField.LOCATION:
        # "Hauptstr. 8a" and "Hauptstraße 8a, DEUTSCHLAND" are one address.
        address = re.sub(r"(?i)str(?:\.|aße\b|asse\b)", "str ", finding.value)
        return finding.field, (finding.site or " ".join(w for w in tokens(address) if w not in ("deutschland", "germany"))), finding.detail
    return finding.field, "".join(tokens(finding.value)), "" if finding.field is ClaimField.LEGAL_NAME else "".join(tokens(finding.detail))


_UP_TO = re.compile(r"\b(?:knapp|fast|nahezu|nearly|almost)\s*$", re.IGNORECASE)
_MORE_THAN = re.compile(r"(?:\b(?:über|mehr als|gut|more than|over)|>)\s*$", re.IGNORECASE)
_ABOUT = re.compile(r"\b(?:rund|etwa|circa|ca\.?|zirka|ungefähr|around|about|approximately|approx\.?)\s*$", re.IGNORECASE)
ROUNDING = 0.05


def _rounds(rough: Finding, exact: Finding) -> bool:
    """"Rund 700" is the rounded form of 712, not a contradiction. The text has to say that it is rounded, the number
    has to be round, and the direction has to fit: "über 700" never means 690."""
    a, b = int(rough.value), int(exact.value)
    if a % 10 or a >= 100 and a % 50 or abs(a - b) > ROUNDING * b:
        return False
    text = clean(rough.quotation)
    for m in mentions(text.replace("\n", " ")):
        if m.value == a:
            before = text.replace("\n", " ")[: m.start]
            return bool(_ABOUT.search(before) or _MORE_THAN.search(before) and b >= a or _UP_TO.search(before) and b <= a)
    return False


def _contradicts(a: Finding, b: Finding) -> bool:
    if a.field is not b.field:
        return False
    if a.field is ClaimField.EMPLOYEE_COUNT:
        same_place = a.scope == b.scope and (a.scope != "location" or (
            a.site == b.site if a.site or b.site else same_town(a.place or "", b.place or "")))
        return same_place and a.value != b.value and not (_rounds(a, b) or _rounds(b, a))
    if a.field is ClaimField.MEALS:
        return {a.detail, b.detail} == {"canteen", "no_canteen"}
    return a.field is ClaimField.LEGAL_NAME and _identity(a) != _identity(b)


def merge(findings: Iterable[Finding]) -> list[Finding]:
    """One finding per fact. Supported facts that contradict each other are all withdrawn: code cannot tell which
    one is right, unless both carry a year and one is newer."""
    supported: dict[tuple, Finding] = {}
    rejected: dict[tuple, Finding] = {}
    for finding in findings:
        if not finding.supported:
            rejected.setdefault((finding.field, finding.value, finding.quotation, finding.reason, finding.method), finding)
            continue
        key = _identity(finding)
        first = supported.get(key)
        if first is None:
            supported[key] = finding
        elif finding.method != first.method and finding.method not in first.also_found_by:
            supported[key] = replace(first, also_found_by=(*first.also_found_by, finding.method))
    kept = list(supported.values())
    out: list[Finding] = []
    for finding in kept:
        rivals = [other for other in kept if other is not finding and _contradicts(finding, other)]
        newest = finding.as_of and all(r.as_of and r.as_of < finding.as_of for r in rivals)
        if rivals and not newest:
            others = ", ".join(sorted({r.value for r in rivals}))
            finding = replace(finding, outcome=Outcome.REJECTED, failed_check="conflict",
                              reason=f"another supported statement says {others}")
        out.append(finding)
    return out + list(rejected.values())


def research(
    company: CompanyContext, documents: Sequence[SourceDocument], discovery: DiscoveryConfig,
    provider: AIProvider | None = None,
) -> ResearchResult:
    """All three methods on the same documents. Without a provider, `ai` stays empty and the rest still works."""
    ordered = order_documents(documents)
    keyed = {f"S{n}": document for n, document in enumerate(ordered, start=1)}
    baseline = run_deterministic(company, ordered, discovery)
    ai = run_ai(company, keyed, provider) if provider else AIRun()
    checked = [validate_claim(c, keyed, company, method=DETERMINISTIC) for c in deterministic_claims(company, keyed, baseline)]
    # Conflicts found inside one method are judged again on the whole set.
    ai_again = [replace(f, outcome=Outcome.SUPPORTED, failed_check=None, reason=None) if f.failed_check == "conflict" else f
                for f in ai.findings]
    return ResearchResult(company, ordered, baseline, ai, merge([*ai_again, *checked]))
