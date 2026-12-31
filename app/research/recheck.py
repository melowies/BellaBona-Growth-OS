"""Before a fact enters the company record: is its statement still about this company and this site?

Stored findings were judged by the rules and the company record of their day. Both may have changed since. This judges the
quotation again in its stored page. A doubt about the owner or the place refuses the fact. Any other doubt, and a page whose
text is not stored, only means that a person has to compare this one fact with its source.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass

from app.research import signals
from app.research.attribution import mark_agency
from app.research.claims import ClaimField, CompanyContext, ProposedClaim
from app.research.config import Intelligence
from app.research.extended import checks, judge
from app.research.extract import prove_own_site
from app.research.extract_stage import stored_documents
from app.research.headcount import CLAIMED_SCOPES
from app.research.store import ResearchStore


@dataclass(frozen=True)
class Doubt:
    reason: str
    refuses: bool = True


NO_TEXT = Doubt("the text of its page is not stored, so its quotation could not be checked again", refuses=False)
_OWNER_OR_PLACE = frozenset({"entity", "location", "scope", "injection"})


def recheck(store: ResearchStore, company: CompanyContext, config: Intelligence, finding_ids: Collection[int]) -> dict[int, Doubt]:
    """The doubt by finding. A finding without one is left out."""
    if not finding_ids:
        return {}
    documents = {d.url: d for d in mark_agency(company, prove_own_site(company, stored_documents(store, _company_of(store, finding_ids))))}
    rules, out = checks(config), {}
    already = _checked_before_text_was_removed(store)
    marks = ", ".join("?" * len(finding_ids))
    for row in store.query(f"SELECT f.*, d.url FROM findings f JOIN documents d ON d.id = f.document_id WHERE f.id IN ({marks})", tuple(finding_ids)):
        details, document = json.loads(row["details"]), documents.get(row["url"])
        if details.get("machine_readable"):
            continue
        if document is None or not document.source.find(row["quotation"] or ""):
            if row["id"] not in already:
                out[row["id"]] = NO_TEXT
            continue
        vacancy = row["field"] == ClaimField.BUYING_SIGNAL.value and details.get("detail") == signals.VACANCY
        claim = ProposedClaim(
            source="S1", quotation=row["quotation"], field=ClaimField.HIRING if vacancy else ClaimField(row["field"]), value=row["value"] or "", entity=details.get("entity") or company.name,
            scope=CLAIMED_SCOPES.get(details.get("scope"), "none"), place=details.get("place"), detail=details.get("detail"), as_of=None, confidence="medium")  # without its date: the date is no question of whom it is about, and would be judged first
        again = judge(claim, {"S1": document}, company, config, method=str(details.get("method") or ""), rules=rules)
        if not again.supported:
            place = again.failed_check in _OWNER_OR_PLACE
            out[row["id"]] = Doubt(str(again.reason) if again.reason else "it is not clear whom the statement is about", refuses=place)
        elif row["field"] == ClaimField.EMPLOYEE_COUNT.value and (again.scope, vars(again.site) if again.site else None) != (details.get("scope"), details.get("site")):
            out[row["id"]] = Doubt("it is now read as a number for another site or area")
    return out


def _checked_before_text_was_removed(store: ResearchStore) -> frozenset[int]:
    """Only the sanitised copy of the public demo has this table: it carries no page texts, so scripts/build_demo_seed.py
    checks every quotation against its full page first and lists the findings that passed."""
    if not store.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checked_findings'"):
        return frozenset()
    return frozenset(int(r["id"]) for r in store.query("SELECT id FROM checked_findings"))


def _company_of(store: ResearchStore, finding_ids: Collection[int]) -> int:
    return int(store.query("SELECT company_id FROM findings WHERE id = ?", (next(iter(finding_ids)),))[0]["company_id"])
