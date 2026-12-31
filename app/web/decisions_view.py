"""Decisions of a person, added to the finished view of the proposed facts. How the facts themselves are shown stays in `results_view`."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.modules.acceptance import service as acceptance
from app.research import fact_words as say
from app.research.decisions import Decision
from app.research.display import plain_text, web_link
from app.research.recheck import Doubt
from app.research.results import CompanyResults
from app.web.evidence import shorten
from app.web.results_view import QUOTE_LIMIT, VALUE_LIMIT


def words(d: Decision) -> dict[str, Any]:
    return {
        "id": d.id, "key": d.key, "accepted": d.accepted, "state": "Accepted" if d.accepted else "Rejected", "by": plain_text(d.by), "on": say.day(d.on),
        "field": say.FIELDS.get(str(d.note["field"]), say.capital(say.words(d.note["field"]))), "value": shorten(plain_text(str(d.note["text"])), VALUE_LIMIT),
        "quote": shorten(plain_text(str(d.note.get("quotation") or "")), QUOTE_LIMIT), "link": web_link(d.note.get("url")), "url": d.note.get("url"),
        "date": d.note.get("date") or "Undated", "replaced": plain_text(str(d.note.get("replaced") or ""))}


def moment(at: object) -> str:
    """Day and time on the clock of this computer."""
    try:
        at = datetime.fromisoformat(at) if isinstance(at, str) else at
    except ValueError:
        return ""
    if not isinstance(at, datetime):
        return ""
    at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone()
    return f"{say.day(at.date().isoformat())}, {at:%H:%M}"


def _entry(d: Decision) -> dict[str, Any]:
    size = (d.note.get("batch") or {}).get("size", 1)
    return words(d) | {
        "at": moment(d.at), "undone": d.undone, "undone_by": plain_text(str(d.note.get("undone_by") or "")), "undone_at": moment(d.note.get("undone_at")),
        "together": size if size > 1 else None, "to_compare": plain_text(str(d.note.get("to_compare") or ""))}


def add_decisions(
    session: Session, company_id: int, results: CompanyResults, section: dict[str, Any], score: dict[str, Any] | None, doubts: Mapping[int, Doubt],
) -> None:
    shown, gone = acceptance.overview(session, company_id, results.facts or [], words, doubts)
    accepted = set()
    for fact in (f for g in section["groups"] for f in g["facts"]):
        fact["decision"] = found = shown.get(int(fact["ref"].removeprefix("fact-")))
        if found and found.get("accepted"):
            accepted.add(fact["ref"])
            fact["check"] = False  # a person did compare it with its source
        if found and "refused" in found:  # still open
            section["open"] = section.get("open", 0) + 1
            # What a selection of all takes: nothing that needs a closer look at one fact.
            found["simple"] = not (found["refused"] or found["conflict"] or found["look"] or fact["check"])
    for component in score["components"] if score else ():
        for fact in component["facts"]:
            fact["check"] = fact["check"] and fact["ref"] not in accepted
    section["earlier_decisions"] = gone
    section["history"] = [_entry(d) for d in acceptance.history(session, company_id)]
    section["decided"] = {k: sum(bool(d.get("made")) and d["accepted"] == (k == "accepted") for d in shown.values()) + sum(d["accepted"] == (k == "accepted") for d in gone)
                          for k in ("accepted", "rejected")}
