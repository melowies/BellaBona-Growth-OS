"""A verified copy of the database file before its schema changes. Without a good copy the migration does not start."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from sqlalchemy.engine import Engine

from app.core.errors import ConfigurationError
from app.core.logging import get_logger
from app.db.base import utc_now

_SPARE_BYTES = 50 * 1024 * 1024


def database_file(engine: Engine) -> Path | None:
    """The file behind a SQLite engine. None for a database in memory or on a server."""
    name = engine.url.database
    if engine.dialect.name != "sqlite" or not name or name == ":memory:" or name.startswith("file:"):
        return None
    return Path(name)


def backup_before_migration(engine: Engine, version: int) -> Path | None:
    """Copies the database to `backups/` beside it, checks the copy and returns its path. Raises if any of it fails."""
    source = database_file(engine)
    if source is None:
        return None
    final = source.parent / "backups" / f"{source.stem}-v{version}-{utc_now():%Y%m%d-%H%M%S-%f}.db"
    partial = final.with_suffix(".partial")  # a copy that was never checked must not look like a backup
    try:
        final.parent.mkdir(exist_ok=True)
        size, free = source.stat().st_size, shutil.disk_usage(final.parent).free
        if free < size + _SPARE_BYTES:
            raise ConfigurationError(f"{size // 2**20 + 50} MB are needed, {free // 2**20} MB are free")
        with closing(sqlite3.connect(source, timeout=30, isolation_level=None)) as live, closing(sqlite3.connect(partial)) as copy:
            live.execute("BEGIN")  # one reading transaction, so that the counts belong to the state that was copied
            expected = _row_counts(live)
            live.backup(copy)
            live.execute("ROLLBACK")
        with closing(sqlite3.connect(partial)) as copy:
            if (problem := copy.execute("PRAGMA integrity_check(1)").fetchone()[0]) != "ok":
                raise ConfigurationError(f"the copy is damaged: {problem}")
            if _row_counts(copy) != expected:
                raise ConfigurationError("the copy does not hold the same rows")
        partial.replace(final)
    except (OSError, sqlite3.Error, ConfigurationError) as exc:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
        raise ConfigurationError(f"The database was not changed, because its backup failed: {exc}") from exc
    get_logger("app.db").info("Backup before migration from schema %d: %s", version, final)
    return final


def _row_counts(db: sqlite3.Connection) -> dict[str, int]:
    names = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return {name: db.execute('SELECT count(*) FROM "{}"'.format(name.replace('"', '""'))).fetchone()[0] for name in names}
