"""Runs the sources for one company and stores what they deliver."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.discovery.http import DiscoveryInterrupted
from app.research.claims import CompanyContext
from app.research.config import Budget
from app.research.sources.base import NO_MATCH, OK, CollectedDocument, Source, with_origin
from app.research.store import ResearchStore


@dataclass
class CollectionReport:
    read: int = 0  # readable documents with new content
    unchanged: int = 0
    duplicates: int = 0
    unread: list[tuple[str, str, str]] = field(default_factory=list)  # address, status, reason
    unmatched: list[tuple[str, str]] = field(default_factory=list)  # address, reason: asked, but not certainly this company
    home: CollectedDocument | None = None  # the first page of the company's own website, which decides about the rest
    failed_sources: list[tuple[str, str]] = field(default_factory=list)


def collect(
    store: ResearchStore, sources: Iterable[Source], company_id: int, company: CompanyContext, budget: Budget, *,
    report: CollectionReport | None = None,
) -> CollectionReport:
    """Each document is stored before the next one is requested, so an interruption loses one page at most.

    `report` continues an earlier collection with the sources that failed in it."""
    report = report or CollectionReport()
    report.failed_sources = []
    store.remember_company(company_id, company.name, company.website)
    for source in sources:
        if not source.info.enabled:
            continue
        try:
            for document in source.documents(company_id, company, budget):
                document = with_origin(document, source.info, company.name)
                saved = store.save(company_id, document)
                if document.official and report.home is None:
                    report.home = document
                if document.status == NO_MATCH:
                    report.unmatched.append((document.url, document.status_reason or ""))
                elif document.status != OK:
                    report.unread.append((document.url, document.status, document.status_reason or ""))
                elif not saved.is_new:
                    report.unchanged += 1
                elif saved.duplicate_of is not None:
                    report.duplicates += 1
                else:
                    report.read += 1
        except DiscoveryInterrupted:
            raise
        except Exception as exc:  # one source must not cost the results of the others
            report.failed_sources.append((source.info.key, f"{type(exc).__name__}: {exc}"[:300]))
    return report
