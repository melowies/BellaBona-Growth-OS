"""Carries a visitor's changes over to a newer seed, so that nobody has to reset after a release.

A row number means nothing across seeds: message 5 of last week can be another company's draft today. So every stored
row says what it was made on (`MARK`): the version of the seed, the seed row before the change (`was`), what that row is
(`is`, its identity) and what the rows it points at are (`refs`). On a newer seed

- a changed row goes to the row with the same identity, and only its changed columns; if there is none (the draft,
  creative or company is another one now) the change is dropped;
- a row the visitor added gets a new number, and what points at it follows; if what it points at is gone, it is dropped;
- deletions are not repeated: the new seed says what exists.

Rows stored before the mark existed are read against `legacy_releases.json.gz`, the rows of the releases that were
published without it (scripts/build_demo_legacy.py).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from app.demo.store import Change

log = logging.getLogger("app.demo")

MARK = "_demo"
TRACKED = ("growth_os.db", "outreach_simulation.db")  # research.db holds only what is calculated from these and the seed
LEGACY = Path(__file__).with_name("legacy_releases.json.gz")
Row = dict[str, Any]

# Parents before children: a child needs the new number of its parent.
ORDER = ("campaigns", "companies", "company_locations", "research_evidence", "decision_makers", "buying_signals", "inbound_leads",
         "voice_call_sessions", "outreach_sequences", "outreach_messages", "human_approvals", "crm_activities", "follow_up_tasks",
         "creative_briefs", "creative_assets")
REFS = {
    "companies": {"campaign_id": "campaigns"},
    "company_locations": {"company_id": "companies"},
    "research_evidence": {"company_id": "companies", "location_id": "company_locations"},
    "decision_makers": {"company_id": "companies", "evidence_id": "research_evidence"},
    "buying_signals": {"company_id": "companies", "evidence_id": "research_evidence"},
    "inbound_leads": {"company_id": "companies"},
    "voice_call_sessions": {"company_id": "companies", "campaign_id": "campaigns", "decision_maker_id": "decision_makers"},
    "outreach_sequences": {"company_id": "companies", "campaign_id": "campaigns", "decision_maker_id": "decision_makers"},
    "outreach_messages": {"sequence_id": "outreach_sequences"},
    "human_approvals": {"message_id": "outreach_messages"},
    "crm_activities": {"company_id": "companies", "campaign_id": "campaigns"},
    "follow_up_tasks": {"company_id": "companies", "sequence_id": "outreach_sequences", "decision_maker_id": "decision_makers", "activity_id": "crm_activities"},
    "creative_briefs": {"campaign_id": "campaigns"},
    "creative_assets": {"brief_id": "creative_briefs"},
}
OPTIONAL = {"location_id", "evidence_id", "decision_maker_id", "activity_id"}  # a row makes sense without them
# All that a visitor can change about a company. Rows without a mark are merged only here, never in what a release corrects.
LEGACY_COLUMNS = {"companies": {
    "discovery_status", "exclusion_reason", "exclusion_category", "status_reason", "restored_manually", "industry", "industry_original",
    "industry_manual", "industry_confidence", "industry_reason", "pipeline_stage", "qualified_at", "verification_status",
    "company_wide_employee_count", "canteen_status", "legal_name", "employee_info", "research_status"}}


class Seed:
    """The rows of one seed database, as published. `earlier`: the rows that were different in an earlier release."""

    def __init__(self, path: Path, earlier: dict[str, dict[str, Row | None]] | None = None) -> None:
        self._db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True)
        self._db.row_factory = sqlite3.Row
        self._earlier = earlier or {}
        self._tables = {n for (n,) in self._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self._index: dict[str, dict[str, int]] = {}
        self._cache: dict[tuple[str, int], Row | None] = {}

    def close(self) -> None:
        self._db.close()

    def get(self, table: str, rid: object) -> Row | None:
        if table not in self._tables or not isinstance(rid, int):
            return None
        if str(rid) in (earlier := self._earlier.get(table, {})):
            return earlier[str(rid)]
        if (key := (table, rid)) not in self._cache:
            row = self._db.execute(f'SELECT * FROM "{table}" WHERE rowid=?', (rid,)).fetchone()
            self._cache[key] = None if row is None else {k: row[k] for k in row.keys()}
        return self._cache[key]

    def identity(self, table: str, row: Row | None) -> str | None:
        """What a row is, independent of its number. Two seeds that hold the same thing give the same answer."""
        if row is None:
            return None

        def of(parent: str, column: str) -> str | None:
            return self.identity(parent, self.get(parent, row.get(column)))

        if table == "campaigns":
            what: list[object] = [row.get("name")]
        elif table == "companies":
            what = [of("campaigns", "campaign_id"), row.get("dedupe_key")]
        elif table in ("company_locations", "research_evidence", "decision_makers", "buying_signals"):
            what = [of("companies", "company_id"), row.get("dedupe_key") or row.get("fingerprint")]
        elif table == "outreach_sequences":
            what = [of("companies", "company_id"), row.get("persona_key"), row.get("channel"), row.get("created_at")]
        elif table == "outreach_messages":
            sequence = self.get("outreach_sequences", row.get("sequence_id")) or {}
            what = [self.identity("companies", self.get("companies", sequence.get("company_id"))), sequence.get("persona_key"),
                    *(row.get(k) for k in ("channel", "step_number", "language", "subject", "body"))]
        elif table == "human_approvals":
            note = _note(row)
            parent = _about(row)
            about = of(parent, "message_id" if parent == "outreach_messages" else "entity_id")
            what = [row.get("entity_type"), about, note.get("subject"), note.get("body"), note.get("key")]
        elif table == "creative_briefs":
            what = [of("campaigns", "campaign_id"), row.get("created_at")]
        elif table == "creative_assets":
            what = [row.get(k) for k in ("asset_type", "format", "content_text")]
        else:
            what = [row.get("id"), row.get("created_at")]
        return hashlib.sha256(json.dumps([table, *what], ensure_ascii=False, default=str).encode()).hexdigest()[:16]

    def find(self, table: str, identity: str | None, rid: int) -> int | None:
        """The number of the row with this identity, the former one if it still fits."""
        if identity is None or table not in self._tables:
            return None
        if self.identity(table, self.get(table, rid)) == identity:
            return rid
        if table not in self._index:
            rows = self._db.execute(f'SELECT rowid AS _rowid, * FROM "{table}" ORDER BY rowid')
            self._index[table] = {self.identity(table, {k: r[k] for k in r.keys() if k != "_rowid"}): r["_rowid"] for r in rows.fetchall()}
        return self._index[table].get(identity)


def _about(row: Row) -> str:
    """The table a row of human_approvals is about."""
    return {"outreach_message": "outreach_messages", "creative_test": "creative_assets"}.get(str(row.get("entity_type")), "companies")


def _rank(table: str, row: Row) -> int:
    """Figures of a creative test follow the creatives, which come last."""
    return len(ORDER) if table == "human_approvals" and _about(row) == "creative_assets" else ORDER.index(table)


def _note(row: Row) -> Row:
    try:
        note = json.loads(row.get("review_note") or "{}")
    except ValueError:
        return {}
    return note if isinstance(note, dict) else {}


def references(table: str, row: Row) -> dict[str, tuple[str, int]]:
    """Column -> (table, number) of everything this row points at."""
    found = {c: (parent, row[c]) for c, parent in REFS.get(table, {}).items() if isinstance(row.get(c), int)}
    if table == "human_approvals" and isinstance(row.get("entity_id"), int):
        found["entity_id"] = (_about(row), row["entity_id"])
    external = str(row.get("external_id") or "")
    if table == "crm_activities" and external.startswith("voice:") and external[6:].isdigit():
        found["external_id"] = ("voice_call_sessions", int(external[6:]))
    return found


def mark(seed: Seed, version: str, table: str, rid: int, row: Row) -> Row:
    """What the stored row was made on, read from the seed of this release."""
    was = seed.get(table, rid)
    if was is not None and was.get("created_at") != row.get("created_at"):
        was = None  # the number of a removed row was used again
    if was is not None:
        return {"v": version, "was": was, "is": seed.identity(table, was)}
    refs = {column: seed.identity(parent, found) for column, (parent, number) in references(table, row).items() if (found := seed.get(parent, number))}
    return {"v": version, "refs": refs}


def is_current(changes: Sequence[Change], version: str) -> bool:
    """Whether these rows were made on this very seed, so they can be put back by their numbers."""
    for change in changes:
        if change["db"] not in TRACKED:
            return False
        if change["data"] is not None:
            try:
                if json.loads(change["data"])[MARK]["v"] != version:
                    return False
            except (ValueError, KeyError, TypeError):
                return False
    return True


def _legacy_releases() -> list[dict[str, Any]]:
    return json.loads(gzip.decompress(LEGACY.read_bytes())) if LEGACY.is_file() else []


def _without_mark(seed_path: Path, database: str, rows: list[tuple[str, int, Row]]) -> tuple[Seed, dict[tuple[str, int], Row]]:
    """(the release these rows were made on, their marks). It is the release that knows most of the rows they changed."""
    releases = [Seed(seed_path, r.get(database)) for r in _legacy_releases()] or [Seed(seed_path)]

    def known(release: Seed) -> int:
        return sum((was := release.get(t, rid)) is not None and was.get("created_at") == row.get("created_at") for t, rid, row in rows)

    best = max(reversed(releases), key=known)  # the latest one of equals
    for other in releases:
        if other is not best:
            other.close()
    return best, {(t, rid): mark(best, "", t, rid, row) for t, rid, row in rows}


def migrate(folder: Path, pristine: Path, changes: Sequence[Change]) -> None:
    """Puts changes made on another release into `folder`, a fresh copy of this release, as far as they still apply."""
    for database in TRACKED:
        if not (folder / database).is_file():
            continue
        marked: list[tuple[str, int, Row, Row]] = []
        unmarked: list[tuple[str, int, Row]] = []
        for change in changes:
            if change["db"] != database or change["data"] is None or change["tbl"] not in ORDER:
                continue
            try:
                row = json.loads(change["data"])
                note = row.pop(MARK, None)
                (marked.append((change["tbl"], int(change["rid"]), row, note)) if note else unmarked.append((change["tbl"], int(change["rid"]), row)))
            except (ValueError, TypeError, AttributeError):
                log.warning("A stored demo row cannot be read and is left out")
        if not marked and not unmarked:
            continue
        seed = Seed(pristine / database)
        try:
            if unmarked:
                release, notes = _without_mark(pristine / database, database, unmarked)
                try:
                    for table, rid, row in unmarked:
                        note = notes[table, rid] | {"legacy": True}
                        marked.append((table, rid, row, note))
                finally:
                    release.close()
            with closing(sqlite3.connect(folder / database, timeout=30)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=OFF")
                with db:
                    _Merge(db, seed).run(sorted(marked, key=lambda c: (_rank(c[0], c[2]), c[1])))
        finally:
            seed.close()


class _Merge:
    def __init__(self, db: sqlite3.Connection, seed: Seed) -> None:
        self.db, self.seed = db, seed
        self.numbers: dict[tuple[str, int], int] = {}  # the visitor's number -> the number in this release
        self.added: set[tuple[str, int]] = set()  # of the visitor's numbers, those of rows they added
        tables = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        self.columns = {t: [r[1] for r in db.execute(f'PRAGMA table_info("{t}")')] for t in tables}

    def run(self, changes: list[tuple[str, int, Row, Row]]) -> None:
        self.changes = changes
        self.added = {(t, rid) for t, rid, _, note in changes if note.get("was") is None}
        for table, rid, row, note in changes:
            if table not in self.columns:
                continue
            try:
                number = self.insert(table, rid, row, note) if note.get("was") is None else self.update(table, rid, row, note)
            except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
                log.warning("A stored %s row is left out: %s", table, type(exc).__name__)
                continue
            if number is not None:
                self.numbers[table, rid] = number

    def current(self, table: str, number: int) -> Row | None:
        row = self.db.execute(f'SELECT * FROM "{table}" WHERE rowid=?', (number,)).fetchone()
        return None if row is None else {k: row[k] for k in row.keys()}

    def update(self, table: str, rid: int, row: Row, note: Row) -> int | None:
        """Only what the visitor changed, and only if this release did not change the same."""
        was: Row = note["was"]
        number = self.seed.find(table, note["is"], rid)
        now = None if number is None else self.current(table, number)
        if now is None:
            return None
        skip = {"id", "updated_at", *REFS.get(table, ())} | ({"entity_id"} if table == "human_approvals" else set())
        mine = {c: v for c, v in row.items() if c in now and c not in skip and v != was.get(c)}
        if note.get("legacy") and table in LEGACY_COLUMNS:
            mine = {c: v for c, v in mine.items() if c in LEGACY_COLUMNS[table]}
        if "review_note" in mine:
            before, after = _note(was), _note(row)
            mine["review_note"] = json.dumps(_note(now) | {k: v for k, v in after.items() if v != before.get(k)}, ensure_ascii=False)
        if any(now[c] not in (was.get(c), v) for c, v in mine.items() if c != "review_note"):
            return None
        if mine:
            if "updated_at" in now and row.get("updated_at"):
                mine["updated_at"] = row["updated_at"]
            self.db.execute(f'UPDATE "{table}" SET {", ".join(f"{_quoted(c)}=?" for c in mine)} WHERE rowid=?', (*mine.values(), number))
        return number

    def insert(self, table: str, rid: int, row: Row, note: Row) -> int | None:
        row = {c: v for c, v in row.items() if c in self.columns[table] and c != "id"}
        for column, (parent, number) in references(table, row).items():
            if (parent, number) in self.added:
                found = self.numbers.get((parent, number))
            else:
                found = self.seed.find(parent, note.get("refs", {}).get(column), number)
            if found is None and column not in OPTIONAL:
                return None
            row[column] = f"voice:{found}" if column == "external_id" else found
        if table == "outreach_sequences" and self.written_by_release(rid, row):
            return None
        decision = table == "human_approvals" and row.get("entity_type") == "research_fact"
        if decision and not self.renumber(row):
            return None
        names = ", ".join(map(_quoted, row))
        return self.db.execute(f'INSERT INTO "{table}" ({names}) VALUES ({", ".join("?" * len(row))})', tuple(row.values())).lastrowid

    def written_by_release(self, rid: int, row: Row) -> bool:
        """The visitor wrote drafts where there were none. If this release has its own, those are the newer ones."""
        languages = {r.get("language") for t, _, r, _ in self.changes if t == "outreach_messages" and r.get("sequence_id") == rid}
        return any(self.db.execute(
            "SELECT 1 FROM outreach_sequences s JOIN outreach_messages m ON m.sequence_id=s.id WHERE s.company_id=? AND s.persona_key=? AND s.channel=? AND m.language=?",
            (row["company_id"], row["persona_key"], row["channel"], language)).fetchone() for language in languages)

    def renumber(self, row: Row) -> bool:
        """A decision about a fact remembers the rows it changed, to undo them. False if one of them could not be carried over."""
        note = _note(row)
        for entry in note.get("changes") or ():
            key = (entry["table"], entry["id"])
            number = self.numbers.get(key)
            if number is None:
                if key in self.added or any((t, rid) == key for t, rid, _, _ in self.changes):
                    self.drop_rows_of(note)
                    return False
                continue
            if note.get("evidence_id") == entry["id"] and entry["table"] == "research_evidence":
                note["evidence_id"] = number
            entry["id"] = number
            if "snapshot" in entry:
                now = self.current(entry["table"], number) or {}
                entry["snapshot"] |= {c: now[c] for c in ("id", *REFS.get(entry["table"], ())) if c in entry["snapshot"] and c in now}
        row["review_note"] = json.dumps(note, ensure_ascii=False)
        return True

    def drop_rows_of(self, note: Row) -> None:
        for entry in note.get("changes") or ():
            key = (entry["table"], entry["id"])
            if entry.get("created") and key in self.numbers:
                self.db.execute(f'DELETE FROM "{entry["table"]}" WHERE rowid=?', (self.numbers[key],))


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
