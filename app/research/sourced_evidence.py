"""The source-checked statements of the live records (see sourced.py) as input of the facts."""

from __future__ import annotations

import json
from collections.abc import Sequence

from app.db.models import ResearchEvidence
from app.research.facts import Evidence
from app.research.personas import persona_of
from app.research.site_estimate import Claim
from app.research.sourced import COUNT_FIELDS, PREFIX

_KIND = {"official": "about", "press": "press", "directory": "press"}
_COUNTS = (*COUNT_FIELDS, "site_share", "one_site")


def _payload(row: ResearchEvidence) -> dict[str, str]:
    return json.loads(row.value_text or "{}")


def claims_of(rows: Sequence[ResearchEvidence]) -> list[Claim]:
    out = []
    for row in rows:
        field = row.field_name.removeprefix(PREFIX)
        if row.field_name.startswith(PREFIX) and field in _COUNTS:
            data = _payload(row)
            out.append(Claim(row.id, field, data["value"], row.excerpt, row.source_url, data["quality"], data["as_of"], row.retrieved_at.date(), data.get("detail") or ""))
    return out


def evidence_of(rows: Sequence[ResearchEvidence]) -> list[Evidence]:
    """Canteen, contact, signal and benefit statements. A person named here is not confirmed as a buyer."""
    out = []
    for row in rows:
        field = row.field_name.removeprefix(PREFIX)
        if not row.field_name.startswith(PREFIX) or field in _COUNTS:
            continue
        data = _payload(row)
        value, detail, quality, as_of = data["value"], data.get("detail") or None, data["quality"], data["as_of"]
        details: dict[str, object] = {"expired": False}
        if field == "canteen":
            name, detail = "meals", value
        elif field == "decision_maker":
            name, details = "decision_maker", {"persona": persona_of(detail)}
        elif field == "signal":
            name = "buying_signal"
            details = {"status": "completed", "event_date": as_of, "date_basis": "text" if as_of else None, "topic": None}
        else:
            name = "benefit"
        out.append(Evidence(row.id, name, value, row.excerpt, row.source_url, row.retrieved_at.date(), _KIND[quality], quality,
                            "company" if quality == "official" else row.source_url.split("/")[2], published_on=as_of, detail=detail, as_of=as_of,
                            details=details, live=True))
    return out
