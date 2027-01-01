"""Records which rows of a visitor's database copy changed, and puts them into a fresh copy again.

SQLite triggers note table and rowid, so every way of writing is covered: ORM, plain SQL and background threads.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from app.demo import migrate
from app.demo.store import Change

DATABASES = ("growth_os.db", "research.db", "outreach_simulation.db")
LOG = "_demo_changes"
SKIP = {LOG, "http_cache", "schema_migrations"}


def _connect(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=30)


def _tables(db: sqlite3.Connection) -> list[str]:
    names = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
    return [n for (n,) in names if n not in SKIP]


def watch(folder: Path) -> None:
    """Call after `apply`, so that restored rows are not noted again.

    Only the databases a visitor writes to: research.db is calculated from these and the seed, and must follow the release."""
    for name in migrate.TRACKED:
        if not (folder / name).is_file():
            continue
        with closing(_connect(folder / name)) as db, db:
            db.execute(f"CREATE TABLE IF NOT EXISTS {LOG} (tbl TEXT, rid INTEGER, PRIMARY KEY (tbl, rid))")
            for table in _tables(db):
                for event, rows in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
                    notes = "".join(f"INSERT OR IGNORE INTO {LOG} VALUES ('{table}', {row}.rowid);" for row in rows)
                    db.execute(f'CREATE TRIGGER IF NOT EXISTS "_demo_{event}_{table}" AFTER {event} ON "{table}" BEGIN {notes} END')


def forget(folder: Path) -> None:
    for name in migrate.TRACKED:
        if (folder / name).is_file():
            with closing(_connect(folder / name)) as db, db:
                db.execute(f"DELETE FROM {LOG}")


def _encode(value: object) -> object:
    return {"b64": base64.b64encode(value).decode()} if isinstance(value, bytes) else value


def _decode(value: object) -> object:
    return base64.b64decode(value["b64"]) if isinstance(value, dict) else value


def collect(folder: Path, pristine: Path | None = None, version: str = "") -> list[Change]:
    """The noted rows as they are now. The notes stay until `forget`, so a failed save is tried again.

    With `pristine`, the seed of this release, every row also says what it was made on (see `migrate`)."""
    changes: list[Change] = []
    for name in migrate.TRACKED:
        if not (folder / name).is_file():
            continue
        seed = migrate.Seed(pristine / name) if pristine else None
        with closing(_connect(folder / name)) as db:
            db.row_factory = sqlite3.Row
            for table, rowid in db.execute(f"SELECT tbl, rid FROM {LOG}").fetchall():
                row = db.execute(f'SELECT * FROM "{table}" WHERE rowid=?', (rowid,)).fetchone()
                data = None
                if row is not None:
                    values = {k: _encode(row[k]) for k in row.keys()}
                    if seed:
                        values[migrate.MARK] = migrate.mark(seed, version, table, rowid, values)
                    data = json.dumps(values, ensure_ascii=False, default=_encode)
                changes.append({"db": name, "tbl": table, "rid": rowid, "data": data})
        if seed:
            seed.close()
    return changes


def apply(folder: Path, changes: Sequence[Change]) -> None:
    for name in migrate.TRACKED:
        mine = [c for c in changes if c["db"] == name]
        if not mine or not (folder / name).is_file():
            continue
        with closing(_connect(folder / name)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            with db:
                # Table and column names come from the store, so only names of this database are used.
                known = {t: {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')} for t in _tables(db)}
                for change in mine:
                    if (columns := known.get(change["tbl"])) is not None:
                        db.execute(f'DELETE FROM "{change["tbl"]}" WHERE rowid=?', (change["rid"],))
                for change in mine:
                    if change["data"] is None or (columns := known.get(change["tbl"])) is None:
                        continue
                    row = {k: _decode(v) for k, v in json.loads(change["data"]).items() if k in columns}
                    names = ", ".join(f'"{k}"' for k in row)
                    db.execute(f'INSERT OR REPLACE INTO "{change["tbl"]}" (rowid, {names}) VALUES (?, {", ".join("?" * len(row))})',
                               (change["rid"], *row.values()))
