"""Spend, qualified leads and the chosen winner of a creative test.

The schema has no columns for them, and a new migration would change the local database at the next start. So they are
one row per creative in `human_approvals`, with its own entity type, the figures in `review_note` and a status that
nothing counts as waiting. Whether they are simulated is said by `figures_simulated` of the creative, like the rest.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CreativeAsset, HumanApproval
from app.db.models.enums import ApprovalStatus

ENTITY = "creative_test"  # human_approvals.entity_type; entity_id is the creative


@dataclass(frozen=True)
class Extra:
    spend: float | None = None  # euros
    qualified_leads: int | None = None
    winner: bool = False  # chosen by a person


NONE = Extra()


def _rows(session: Session, assets: Sequence[CreativeAsset]) -> dict[int, HumanApproval]:
    created = {a.id: a.created_at for a in assets}
    found = session.scalars(select(HumanApproval).where(
        HumanApproval.entity_type == ENTITY, HumanApproval.entity_id.in_(created)).order_by(HumanApproval.id))
    # SQLite may give the number of a deleted creative to a new one: a row older than its creative belongs to another.
    return {row.entity_id: row for row in found if row.created_at >= created[row.entity_id]}


def _note(row: HumanApproval | None) -> dict[str, Any]:
    try:
        note = json.loads(row.review_note or "{}") if row else {}
    except ValueError:
        return {}
    return note if isinstance(note, dict) else {}


def extras(session: Session, assets: Sequence[CreativeAsset]) -> dict[int, Extra]:
    return {number: Extra(note.get("spend"), note.get("qualified_leads"), bool(note.get("winner")))
            for number, row in _rows(session, assets).items() for note in (_note(row),)}


def write(session: Session, assets: Sequence[CreativeAsset], values: dict[int, dict[str, Any]]) -> None:
    """Changes only the named entries of the named creatives. The caller commits."""
    rows = _rows(session, assets)
    for number, change in values.items():
        row = rows.get(number)
        if row is None:
            if all(v is None or v is False for v in change.values()):
                continue
            row = HumanApproval(entity_type=ENTITY, entity_id=number, status=ApprovalStatus.APPROVED)
            session.add(row)
        row.review_note = json.dumps(_note(row) | change)
