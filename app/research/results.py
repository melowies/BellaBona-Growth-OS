"""Everything known about one researched company, read for a page: its facts with their sources, what was rejected and why,
and which pages were read. Texts are cleaned here, so nothing behind it sees a raw one."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from app.research.display import plain_text, plain_tree, visible
from app.research.facts import Fact
from app.research.sources.base import OK
from app.research.store import ResearchStore

Row = dict[str, object]
REGISTER = "gleif"  # a register entry is no page of the company


@dataclass(frozen=True)
class CompanyResults:
    facts: list[Row] | None  # None if the pages were never read for facts
    sources: dict[int, Row] = field(default_factory=dict)  # by finding: page title and method
    rejected: list[Row] = field(default_factory=list)
    pages: list[Row] = field(default_factory=list)  # the newest state of every address
    websites: list[Row] = field(default_factory=list)  # proposals for a company without one
    stages: dict[str, Row] = field(default_factory=dict)  # result of the latest run of every stage
    read_at: str | None = None  # when the pages were last read for facts

    @property
    def pages_read(self) -> int:
        return sum(p["status"] == OK and p["source"] != REGISTER for p in self.pages)


def read_results(store: ResearchStore, company_id: int, facts: Sequence[Fact] | None) -> CompanyResults:
    findings = store.query(
        "SELECT f.*, d.url, d.title, d.kind, d.retrieved_at FROM findings f JOIN documents d ON d.id = f.document_id"
        " WHERE f.company_id = ? ORDER BY f.field, f.id", (company_id,))
    sources, rejected = {}, []
    for row in findings:
        details = json.loads(row["details"])
        about = {"title": plain_text(row["title"]), "method": details.get("method")}
        sources[row["id"]] = about
        if row["outcome"] != "supported" and not details.get("expired"):  # expired ones are shown with the facts, as history
            rejected.append(about | {
                "field": row["field"], "value": plain_text(row["value"] or ""), "quotation": plain_text(row["quotation"] or ""), "reason": plain_text(row["reason"] or ""),
                "url": visible(row["url"]), "page": row["page"], "kind": row["kind"], "seen_on": row["retrieved_at"][:10]})
    pages = [
        {"url": visible(r["url"]), "title": plain_text(r["title"]), "kind": r["kind"], "source": r["source"], "status": r["status"], "reason": plain_text(r["status_reason"] or ""),
         "copy": r["duplicate_of"] is not None, "seen_on": r["retrieved_at"][:10]}
        for r in store.query(
            "SELECT * FROM documents WHERE id IN (SELECT max(id) FROM documents WHERE company_id = ? GROUP BY url) ORDER BY status != ?, source, id", (company_id, OK))]
    stages: dict[str, Row] = {}
    read_at = None
    for r in store.query("SELECT stage, result, finished_at FROM job_stages WHERE company_id = ? AND completed > 0 ORDER BY job_id", (company_id,)):
        stages[r["stage"]] = json.loads(r["result"])
        read_at = r["finished_at"] if r["stage"] == "extract" else read_at
    websites = [{"url": visible(r["url"]), "evidence": plain_text(r["evidence"])} for r in store.query(
        "SELECT url, evidence FROM website_proposals WHERE company_id = ? ORDER BY created_at", (company_id,))]
    return CompanyResults(
        None if facts is None else [as_row(f) for f in facts], sources, rejected, pages, websites, plain_tree(stages), read_at or max((r["created_at"] for r in findings), default=None))


def as_row(fact: Fact) -> Row:
    return plain_tree({"field": fact.field, "value": fact.value, "state": fact.state, "confidence": fact.confidence, "finding_ids": fact.finding_ids, "details": fact.details})
