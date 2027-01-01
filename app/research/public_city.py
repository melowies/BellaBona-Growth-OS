"""Research of one company of a live city list, for the public demo.

The same steps as the research jobs of the full application: the website source with its robots and reservation checks,
the extraction with its evidence checks, the resolution into facts and the scoring rules. Only smaller: a few pages, one
question of each kind to the model, and a database in a temporary folder that is deleted with the answer. Nothing is kept.

Without AI capacity the rules alone read the same pages, and the result says so.
"""

from __future__ import annotations

import logging
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from app.ai import AIError, AIProvider
from app.ai.workers_ai import WorkersAIProvider, without_contacts
from app.db.base import utc_now
from app.discovery import netguard
from app.discovery.config import load_discovery_config
from app.discovery.netguard import AddressGuard
from app.research.claims import ClaimField, CompanyContext, Site
from app.research.collect import collect
from app.research.config import Budget, Limits, load_research_config
from app.research.extract import Extraction, extract
from app.research.extract_stage import save_findings, stored_documents
from app.research.imprint_identity import confirmed_by_imprint
from app.research.prospects import CONFIRMED, OPEN, Known, LiveSite, Profile, supporting
from app.research.resolve_stage import LiveRecord, resolve_company
from app.research.results import as_row
from app.research.scoring import calculate
from app.research.scoring_config import load_scoring_rules
from app.research.sources.website import KEY as WEBSITE, WebsiteSource, research_http
from app.research.store import ResearchStore
from app.settings import Settings

log = logging.getLogger(__name__)

PAGES = 4
COLLECT_SECONDS = 30.0
COMPANY = 1  # the only one in the temporary database
# Pages that mostly name people are read by the rules on this server and never sent to the model.
_NOT_FOR_MODEL = frozenset({"imprint", "team"})
_TITLES = frozenset({"dr", "prof", "dipl", "ing", "herr", "frau", "mr", "mrs", "ms", "von", "van", "der", "den", "med", "kfm", "mba"})
HIDDEN = "[name hidden]"


class _Until:
    """The website source, which stops asking for further pages at a deadline."""

    def __init__(self, source: WebsiteSource, deadline: float) -> None:
        self.info, self._source, self._deadline = source.info, source, deadline

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator:
        for document in self._source.documents(company_id, company, budget):
            yield document
            if time.monotonic() >= self._deadline:
                return


def research_company(
    *, name: str, website: str, city: str, country: str, industry: str, minimum: int, settings: Settings,
    provider: AIProvider | None = None, guard: AddressGuard | None = None, drafter: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`industry` is the map's, "unknown" if it states none. `provider` defaults to the gateway of the environment."""
    config = load_research_config(settings)
    config = config.model_copy(update={"limits": Limits(html_bytes=1_500_000, timeout_seconds=6, request_seconds=10)})
    budget = Budget(pages=PAGES, pdfs=0, sitemap_files=0, sitemap_urls=0, search_queries=0, third_party_pages=0,
                    per_kind={"imprint": 1, "about": 1, "careers": 1, "benefits": 1, "locations": 1, "press": 1})
    http_config = load_discovery_config(settings).http.model_copy(update={"max_retries": 0})
    company = CompanyContext(name, website, None, (Site(city),))
    with tempfile.TemporaryDirectory(prefix="city-research-", ignore_cleanup_errors=True) as folder:
        store = ResearchStore(Path(folder) / "research.db")
        http = research_http(http_config, store, guard=guard)
        try:
            deadline = time.monotonic() + COLLECT_SECONDS
            source = _Until(WebsiteSource(http, store, config), deadline)
            with netguard.limited(lambda: max(0.5, deadline + 10 - time.monotonic())):
                report = collect(store, [source], COMPANY, company, budget)
            documents = stored_documents(store, COMPANY)
            result, mode = _read(company, documents, config.intelligence, provider)
            by_url = {d.url: d for d in documents}
            with store.transaction() as db:
                save_findings(db, COMPANY, result.findings, by_url)
            today = utc_now().date()
            facts = resolve_company(store, LiveRecord((Site(city),), minimum), COMPANY, today, config.intelligence)
            profile = _profile(name, city, country, industry, minimum, len(documents))
            if url := confirmed_by_imprint(store, COMPANY, name, profile.sites):
                profile = _profile(name, city, country, industry, minimum, len(documents), imprint=url)
            score = calculate(facts, profile, load_scoring_rules(settings))
            problems = [reason for _, _, reason in report.unread if reason] + [reason for _, reason in report.failed_sources]
        finally:
            http.close()
            store.close()
    names = {f.value for f in result.findings if f.field is ClaimField.DECISION_MAKER}
    known = [f for f in facts if f.value is not None and supporting(f)]
    drafts = drafter([_without_names(as_row(f), names) for f in known]) if drafter and documents else None
    return {
        "company": name, "city": city, "mode": mode, "pages": [{"url": d.url, "kind": d.kind} for d in documents],
        "problems": problems[:3] if not documents else [],
        "facts": [_shown(f, names) | {"by": _found_by(f, result.findings)} for f in known], "drafts": drafts,
        "rejected": sum(1 for f in result.findings if not f.supported),
        "score": {"total": score.total, "possible": score.possible, "level": score.level, "state": score.state,
                  "components": [{"label": c["label"], "points": c["points"], "maximum": c["maximum"]} for c in score.components.values()]},
    }


def _read(company: CompanyContext, documents: list, config, provider: AIProvider | None) -> tuple[Extraction, str]:
    """(findings, how they were read): "ai", "ai_partial" or "rules"."""
    own = provider is None
    if own:
        provider = WorkersAIProvider.from_environment()
    try:
        if provider is not None and documents:
            try:
                result = extract(company, documents, config, provider, max_batches=1,
                                 for_model=lambda d: d.kind not in _NOT_FOR_MODEL)
            except AIError as exc:
                log.warning("City research without AI: %s %s", exc.code, exc.details.get("reason", ""))
            else:
                if result.metrics:
                    return result, "ai_partial" if result.unanswered else "ai"
                return result, "rules"
        return extract(company, documents, config), "rules"
    finally:
        if own and provider is not None:
            provider.close()


def _profile(name: str, city: str, country: str, industry: str, minimum: int, pages: int, *, imprint: str = "") -> Profile:
    return Profile(
        name=name, city=city, country=country, minimum=minimum, sites=(LiveSite(city, inside=True),),
        industry=Known(OPEN, "The industry is unknown") if industry == "unknown" else Known(CONFIRMED, "Industry taken from the map entry"),
        location=Known(CONFIRMED, "The map lists the company in this town"),
        identity=Known(CONFIRMED, f"Identity confirmed by the company's own legal notice: {imprint}") if imprint
        else Known(OPEN, "Only one source knows the company, so its identity is not confirmed"),
        pages_read=pages)


def _found_by(fact, findings) -> str:
    """Who read the statements a fact rests on: "rules", "ai" or "both"."""
    quoted = {(str(i["url"]), str(i["quotation"])) for i in supporting(fact)}
    methods = {m for f in findings if f.supported and (f.source_url, f.quotation) in quoted for m in (f.method, *f.also_found_by)}
    return "both" if {"ai", "deterministic"} <= methods else "ai" if "ai" in methods else "rules"


def _without_names(row: dict[str, Any], names: set[str]) -> dict[str, Any]:
    """The fact as the draft writer gets it. A name in it leaves the marker, and the writer drops such a fact."""
    details = row["details"]
    evidence = [{**i, "quotation": hide_names(str(i.get("quotation") or ""), names)} for i in details.get("evidence") or ()]
    return {**row, "value": hide_names(str(row["value"]), names), "details": {**details, "evidence": evidence}}


def _shown(fact, names: set[str]) -> dict[str, Any]:
    """One fact with its quotations. Names of people are not published by the public demo."""
    value = str(fact.value)
    if fact.field == "decision_maker":
        value = str(fact.details.get("detail") or HIDDEN)
    return {
        "field": fact.field, "value": hide_names(value, names), "state": fact.state, "confidence": fact.confidence,
        "evidence": [{"quotation": hide_names(str(i["quotation"]), names), "url": str(i["url"])} for i in supporting(fact)[:3]],
    }


def hide_names(text: str, names: set[str]) -> str:
    parts: set[str] = set()
    for name in names:
        parts.add(name)
        parts |= {w for w in re.findall(r"[^\W\d_]{3,}", name) if w.casefold() not in _TITLES}
    for part in sorted(parts, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", HIDDEN, text, flags=re.IGNORECASE)
    return without_contacts(re.sub(rf"{re.escape(HIDDEN)}(?:[ .-]+{re.escape(HIDDEN)})+", HIDDEN, text))
