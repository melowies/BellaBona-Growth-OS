"""What a person decided about proposed facts, stored in `human_approvals` of the live records. This part only reads it.

A fact has no lasting number, because facts are calculated again every day. It is recognised by its statements, so a
decision also holds after the company was researched again, and ends as soon as the statements are different ones.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Company, HumanApproval
from app.db.models.enums import ApprovalStatus
from app.research.display import plain_text, visible
from app.research.estimates import STATED
from app.research.facts import ESTIMATED, SITE_HEADCOUNT

ENTITY = "research_fact"  # human_approvals.entity_type; entity_id is the company
UNDONE = ApprovalStatus.CHANGES_REQUESTED  # not "pending", which the overview counts as waiting for somebody
Statement = tuple[str, str, str, str]


@dataclass(frozen=True)
class Decision:
    id: int
    accepted: bool
    by: str
    on: str  # YYYY-MM-DD
    note: Mapping[str, object]
    at: datetime | None = None
    undone: bool = False

    @property
    def key(self) -> str:
        return str(self.note["key"])


def statement(field: object, value: object, url: object, quotation: object) -> Statement:
    """One finding as it is recognised again. Cleaned, because decisions are taken on cleaned text."""
    return str(field), plain_text(str(value or "")), visible(str(url or "")), plain_text(str(quotation or ""))


def own_statements(fact: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The statements behind a fact, without those the company record itself contributes."""
    return [i for i in fact["details"].get("evidence") or () if i["role"] in ("supports", "conflicts") and not i.get("live")]


def statements_of(fact: Mapping[str, object]) -> list[Statement]:
    return sorted({statement(i.get("field") or fact["field"], i["value"], i.get("url"), i.get("quotation")) for i in own_statements(fact)})


def fact_key(fact: Mapping[str, object]) -> str | None:
    """None for a fact that rests on nothing a person could decide about."""
    found = statements_of(fact)
    if not found:
        return None
    d = fact["details"]
    about = [d.get("site"), *((d["low"], d["high"]) if d.get("label") == ESTIMATED else ())] if fact["field"] == SITE_HEADCOUNT else None
    return hashlib.sha256(json.dumps([fact["field"], about, found], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


def decisions_of(session: Session, company: Company) -> list[Decision]:
    """The decisions in force, oldest first."""
    return [d for d in history_of(session, company) if not d.undone]


def history_of(session: Session, company: Company) -> list[Decision]:
    """Every decision ever taken, oldest first, also those a person undid later. Nothing is deleted."""
    rows = session.scalars(select(HumanApproval).where(
        HumanApproval.entity_type == ENTITY, HumanApproval.entity_id == company.id, HumanApproval.status.in_((ApprovalStatus.APPROVED, ApprovalStatus.REJECTED, UNDONE)),
        HumanApproval.decided_at >= company.created_at).order_by(HumanApproval.id))  # SQLite may give the number of a deleted company to a new one
    return [_decision(r, json.loads(r.review_note or "{}")) for r in rows]


def _decision(row: HumanApproval, note: Mapping[str, object]) -> Decision:
    undone = row.status == UNDONE
    # Entries undone before "accepted" was noted: only an accepted fact has changed the record.
    accepted = bool(note.get("accepted", "changes" in note)) if undone else row.status == ApprovalStatus.APPROVED
    return Decision(row.id, accepted, row.reviewed_by or "", row.decided_at.date().isoformat(), note, row.decided_at, undone)


def rejected_statements(decisions: Iterable[Decision]) -> tuple[frozenset[Statement], frozenset[str]]:
    """(findings that must not be used, estimates that must not be used). Rejecting an estimate says nothing against the
    statements it was worked out from."""
    refused = [d for d in decisions if not d.accepted]
    return (frozenset(tuple(s) for d in refused if not d.note.get("derived") for s in d.note["statements"]), frozenset(d.key for d in refused if d.note.get("derived")))


def is_derived(fact: Mapping[str, object]) -> bool:
    return fact["field"] == SITE_HEADCOUNT and fact["details"].get("method") != STATED


def stated_dates(decisions: Iterable[Decision]) -> dict[int, str]:
    """The date of the statement by accepted `research_evidence.id`: accepting an old statement does not make it a new one."""
    return {int(d.note["evidence_id"]): str(d.note["stated_on"]) for d in decisions if d.accepted and d.note.get("stated_on") and d.note.get("evidence_id")}
