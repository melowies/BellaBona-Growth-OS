"""The job stage `extract`: reads the facts of one company from its stored documents and keeps every finding, accepted or not.

The answers of the model are kept one by one, so a company that was interrupted or repeated asks only for what is missing.
The findings are written in one step when all pages were read, and replace the earlier ones of the company.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from app.ai import AIProvider
from app.db.base import utc_now
from app.research.claims import CompanyContext, Finding
from app.research.config import Intelligence
from app.research.documents import SourceDocument
from app.research.extract import extract
from app.research.jobs import PermanentFailure, StageContext
from app.research.queue import StageOutcome
from app.research.sources.base import OK
from app.research.store import ResearchStore, iso
from app.research.text import clean

ProviderFactory = Callable[[Callable[[], bool]], AIProvider]
ANSWER_DAYS = 30  # the same question about the same text is not asked again in this time
_REGISTER = "gleif"  # its records of parent companies and addresses are read by a later step, never as the company's own text


def stored_documents(store: ResearchStore, company_id: int) -> list[SourceDocument]:
    """The newest readable version of every page. Pages with the same text are read once, from the original."""
    rows = store.query(
        "SELECT * FROM documents WHERE id IN (SELECT MAX(id) FROM documents WHERE company_id = ? GROUP BY url) AND status = ? AND source != ?"
        " ORDER BY duplicate_of IS NOT NULL, id", (company_id, OK, _REGISTER))
    out, seen = [], set()
    for row in rows:
        original = row["duplicate_of"] or row["id"]
        if original in seen:
            continue
        digest = row["content_hash"]
        pages = store.text_pages(digest)
        if pages is None and row["duplicate_of"]:  # the text is kept once, with the original
            digest = store.query("SELECT content_hash FROM documents WHERE id = ?", (original,))[0]["content_hash"]
            pages = store.text_pages(digest)
        if not pages or not any(p.strip() for p in pages):
            continue
        seen.add(original)
        pages = tuple(clean(p) for p in pages)
        out.append(SourceDocument(
            url=row["url"], text="\n".join(pages), retrieved_at=_moment(row["retrieved_at"]), kind=row["kind"], title=row["title"], description=row["description"],
            origin="web", official=bool(row["official"]), source_key=row["source"], published_on=row["published_on"], structured_data=row["structured_data"],
            page_starts=_page_starts(pages) if row["pages"] else (), document_id=row["id"]))
    return out


def _moment(text: str) -> datetime:
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _page_starts(pages: tuple[str, ...]) -> tuple[int, ...]:
    """Positions in the cleaned text, where an empty page leaves nothing behind."""
    starts, at = [], 0
    for page in pages:
        starts.append(at)
        at += len(page) + 1 if page else 0
    return tuple(starts)


class ExtractStage:
    name, uses_model = "extract", True

    def __init__(self, store: ResearchStore, read: Callable[[int], CompanyContext | None], config: Intelligence, provider: ProviderFactory | None = None) -> None:
        self._store, self._read, self._config, self._provider = store, read, config, provider

    def run(self, context: StageContext) -> StageOutcome:
        company = self._read(context.company_id)
        if company is None:
            raise PermanentFailure("The company no longer exists")
        documents = stored_documents(self._store, context.company_id)
        provider = self._provider(context.should_stop) if self._provider and documents else None
        source = f"model:{getattr(provider, 'model', '')}"
        since = utc_now() - timedelta(days=ANSWER_DAYS)
        try:
            result = extract(
                company, documents, self._config, provider,
                recall=lambda key: self._store.answer(context.company_id, source, key, since),
                remember=lambda key, answer: self._store.remember_answer(context.company_id, source, key, answer))
        finally:
            if provider is not None:
                provider.close()
        by_url = {d.url: d for d in documents}

        def save(db: sqlite3.Connection) -> None:
            save_findings(db, context.company_id, result.findings, by_url)

        return StageOutcome({
            "documents": len(documents), "accepted": dict(Counter(f.field.value for f in result.findings if f.supported)),
            "rejected": sum(1 for f in result.findings if not f.supported), "requests": result.requests,
            "model_seconds": round(sum(m.wall_seconds for m in result.metrics), 1),
            "unanswered": [f"{name}: {reason}" for name, reason in result.unanswered]}, save)


def save_findings(db: sqlite3.Connection, company_id: int, findings: list[Finding], by_url: dict[str, SourceDocument]) -> None:
    """Replaces the findings of the company."""
    db.execute("DELETE FROM findings WHERE company_id = ?", (company_id,))
    db.executemany(
        "INSERT INTO findings (company_id, document_id, page, field, value, quotation, outcome, reason, details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_row(company_id, f, by_url[f.source_url]) for f in findings if f.source_url in by_url])


def _row(company_id: int, finding: Finding, document: SourceDocument) -> tuple[object, ...]:
    spans = document.source.find(finding.quotation) if document.page_starts else []
    details = {k: v for k, v in {
        **finding.details, "entity": finding.entity, "method": finding.method, "also_found_by": list(finding.also_found_by), "detail": finding.detail,
        "scope": finding.scope, "place": finding.place, "as_of": finding.as_of, "model_confidence": finding.confidence, "failed_check": finding.failed_check,
        "site": vars(finding.site) if finding.site else None,
    }.items() if v not in (None, [])}
    return (company_id, document.document_id, document.page_of(spans[0][0]) if spans else None, finding.field.value, finding.value, finding.quotation,
            finding.outcome.value, finding.reason, json.dumps(details, ensure_ascii=False), iso(utc_now()))
