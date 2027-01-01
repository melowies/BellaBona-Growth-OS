"""The drafts as files for reading. Both name every message a draft, and simulated ones a simulation."""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from typing import Any

from app.discovery.service import csv_safe

STATUS = {"pending_approval": "Waiting for approval", "approved": "Approved, not sent", "rejected": "Rejected", "withdrawn": "Needs a new decision: a fact was withdrawn"}
HEADER = "DRAFT, NOT SENT"
COLUMNS = ("mark", "result_type", "rank", "fit", "company", "town", "persona", "contact", "contact_role", "language", "channel", "step", "purpose", "day", "status", "decided_by", "subject", "message",
           "company_facts", "sources", "evidence_basis", "written_by")
WRITERS = {"ai": "Local AI model, checked against the facts", "template": "Text template", "person": "Edited by a person"}


def _writer(message: dict[str, Any]) -> str:
    return WRITERS["person" if message["edited"] else message["generator"]]


UNCONFIRMED = "Based on cited research, not yet confirmed by a person"


def _basis(messages: Sequence[dict[str, Any]]) -> str:
    """What the sentences about the company rest on. Nothing to say if there are none."""
    used = [f for m in messages for f in m["facts"] if f["kind"] not in ("location", "decision_maker")]
    return "" if not used else UNCONFIRMED if any(f["id"].startswith("p:") for f in used) else "Accepted facts"


def to_csv(rows: Sequence[dict[str, Any]]) -> str:
    out = io.StringIO()
    out.write("\ufeff")
    table = csv.writer(out)
    table.writerow(COLUMNS)
    for entry in rows:
        d = entry["detail"]
        persona = next(p["title"] for p in d["personas"] if p["key"] == d["persona"])
        contact = d["contact"] or {}
        for sequence in d["sequences"]:
            for m in sequence["messages"]:
                table.writerow([csv_safe(v) for v in (
                    HEADER, "SIMULATION, invented company" if entry["simulated"] else "Real company", entry["rank"] or "", entry["fit"] or "", entry["name"], entry["city"], persona,
                    contact.get("words", ""), contact.get("title", ""), d["language_name"], sequence["label"], m["step"], m["label"], m["day"], STATUS.get(m["status"], m["status"]),
                    (m["by"] or "") if m["status"] in ("approved", "rejected") else "", m["subject"] or "", m["body"],
                    "\n".join(f"{f['label']}: {f['shown']}" + (" (proposed, not confirmed by a person)" if f["id"].startswith("p:") else "") for f in m["facts"]), "\n".join(dict.fromkeys(f["url"] for f in m["facts"] if f["url"])), _basis([m]), _writer(m))])
    return out.getvalue()


def _quoted(text: str) -> str:
    return "\n".join(f"> {line}".rstrip() for line in text.split("\n"))


def to_markdown(rows: Sequence[dict[str, Any]], *, simulation: bool, made_on: str) -> str:
    out = [f"# Outreach drafts{': SIMULATION' if simulation else ''}", "",
           f"**{HEADER}.** Made on {made_on}. \"Approved\" means that a person agreed with the text. Nothing was sent, and this application cannot send anything."]
    if simulation:
        out += ["", "**All companies and people in this file are invented.**"]
    if not rows:
        out += ["", "No drafts were written yet."]
    for entry in rows:
        d = entry["detail"]
        persona = next(p["title"] for p in d["personas"] if p["key"] == d["persona"])
        place = f"Rank {entry['rank']}, {entry['fit']}" if entry["rank"] else "Simulation" if entry["simulated"] else entry["fit"]
        contact = f"{d['contact']['words']}, {d['contact']['title']}" + (" (proposed, not confirmed)" if d["contact"]["id"].startswith("p:") else "") if d["contact"] else "no contact accepted"
        out += ["", f"## {entry['name']}", "", f"{place}. Persona: {persona}. Contact: {contact}. Language: {d['language_name']}."]
        if _basis([m for s in d["sequences"] for m in s["messages"]]) == UNCONFIRMED:
            out += ["", f"**{UNCONFIRMED}.**"]
        for sequence in d["sequences"]:
            for m in sequence["messages"]:
                out += ["", f"### {sequence['label']} {m['step']}: {m['label']} (day {m['day']})", "", f"Status: {STATUS.get(m['status'], m['status'])}. Written by: {_writer(m)}.", ""]
                if m["subject"]:
                    out += [f"> **{d['subject_word']}: {m['subject']}**", ">"]
                out += [_quoted(m["body"]), "", "Company facts used:" if m["facts"] else "Company facts used: none."]
                out += [f"- {f['label']}: {f['shown']}" + (f" ([source]({f['url']}))" if f["url"] else "") + (" (proposed, not confirmed by a person)" if f["id"].startswith("p:") else "") for f in m["facts"]]
    return "\n".join(out) + "\n"
