"""Built company rows of a campaign, kept in memory until the database changes.

Building the rows of a campaign takes about a second of CPU. Lists, the map and the CSV export all need the same rows,
so several open pages used to build them at the same time and slow each other down many times over.

SQLite counts every commit made by another connection, in this process or any other (PRAGMA data_version). One
connection that never writes watches that number: while it stays the same, the rows are still exact. Nothing expires
by time, so a page never shows rows older than the last commit. The rows are shared: callers must not change them.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


class SnapshotCache:
    def __init__(self, engine: Engine) -> None:
        url = engine.url
        path = url.database if url.get_backend_name() == "sqlite" and not url.query else None
        # A database in memory has a single shared connection, which cannot see its own commits.
        self._uri = Path(path).resolve().as_uri() + "?mode=ro" if path and path != ":memory:" else None
        self._watcher: sqlite3.Connection | None = None
        self._watch_lock = threading.Lock()
        self._build_locks: dict[Any, threading.Lock] = defaultdict(threading.Lock)
        self._kept: dict[Any, tuple[int, Any]] = {}
        event.listen(engine, "engine_disposed", lambda _engine: self.close())

    def _version(self) -> int | None:
        """The current state of the database, or None when it cannot be told: then nothing is kept."""
        if self._uri is None:
            return None
        with self._watch_lock:
            try:
                if self._watcher is None:
                    self._watcher = sqlite3.connect(self._uri, uri=True, timeout=30, check_same_thread=False)
                return self._watcher.execute("PRAGMA data_version").fetchone()[0]
            except sqlite3.Error:
                return None

    def get(self, key: Any, build: Callable[[], Any]) -> Any:
        # One request builds; the others wait for its result instead of doing the same work next to it.
        with self._build_locks[key]:
            version = self._version()  # before reading: a commit during the build makes the result outdated at once
            kept = self._kept.get(key)
            if version is not None and kept and kept[0] == version:
                return kept[1]
            value = build()
            if version is not None:
                self._kept[key] = (version, value)
            return value

    def close(self) -> None:
        with self._watch_lock:
            if self._watcher is not None:
                self._watcher.close()
                self._watcher = None
            self._kept.clear()  # the next connection counts from a new number


_caches: WeakKeyDictionary[Engine, SnapshotCache] = WeakKeyDictionary()
_caches_lock = threading.Lock()


def cached(session: Session, key: Any, build: Callable[[], Any]) -> Any:
    """The value for the key, built only when the database changed since it was last built."""
    if session.new or session.dirty or session.deleted:
        return build()  # unsaved changes of this request belong to nobody else
    engine = session.get_bind()
    with _caches_lock:
        cache = _caches.get(engine)
        if cache is None:
            cache = _caches[engine] = SnapshotCache(engine)
    return cache.get(key, build)
