"""Where changes of visitors survive a restart: a Cloudflare D1 database behind deploy/demo-store, or a local file.

A change is one row: {"db", "tbl", "rid", "data"}. `data` is the row as JSON, or None if it was deleted.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

import httpx

Change = dict[str, Any]
CHUNK = 500_000  # characters per request


class StoreError(RuntimeError):
    pass


class StoreFull(StoreError):
    """The limit of this session, or of all sessions, is reached."""


class Store(Protocol):
    def load(self, sid: str) -> list[Change]: ...
    def save(self, sid: str, changes: Sequence[Change]) -> None: ...
    def reset(self, sid: str) -> None: ...


class D1Store:
    def __init__(self, url: str, key: str, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(base_url=url.rstrip("/"), timeout=20, headers={"Authorization": f"Bearer {key}"})

    def _call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            answer = self._client.post(path, json=body)
            if answer.status_code == 429:
                raise StoreFull("The demo storage limit is reached")
            answer.raise_for_status()
            return answer.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise StoreError(f"The demo storage does not answer: {type(exc).__name__}") from exc

    def load(self, sid: str) -> list[Change]:
        return self._call("/load", {"sid": sid})["rows"]

    def save(self, sid: str, changes: Sequence[Change]) -> None:
        chunk: list[Change] = []
        size = 0
        for change in changes:
            chunk.append(change)
            size += len(change["data"] or "") + 80
            if size >= CHUNK:
                self._call("/save", {"sid": sid, "rows": chunk})
                chunk, size = [], 0
        if chunk:
            self._call("/save", {"sid": sid, "rows": chunk})

    def reset(self, sid: str) -> None:
        self._call("/reset", {"sid": sid})


class FileStore:
    """For trying the demo on this computer and for tests. On a host with a temporary disk it would forget everything."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path, self._lock = path, threading.Lock()
        self._run("CREATE TABLE IF NOT EXISTS rows (sid TEXT, db TEXT, tbl TEXT, rid INTEGER, data TEXT, PRIMARY KEY (sid, db, tbl, rid))", [()])

    def _run(self, sql: str, parameters: Sequence[Sequence[Any]]) -> None:
        with self._lock, closing(sqlite3.connect(self._path)) as db, db:
            db.executemany(sql, parameters)

    def load(self, sid: str) -> list[Change]:
        with self._lock, closing(sqlite3.connect(self._path)) as db:
            rows = db.execute("SELECT db, tbl, rid, data FROM rows WHERE sid=?", (sid,)).fetchall()
        return [dict(zip(("db", "tbl", "rid", "data"), row)) for row in rows]

    def save(self, sid: str, changes: Sequence[Change]) -> None:
        self._run("INSERT OR REPLACE INTO rows VALUES (?, ?, ?, ?, ?)", [(sid, c["db"], c["tbl"], c["rid"], c["data"]) for c in changes])

    def reset(self, sid: str) -> None:
        self._run("DELETE FROM rows WHERE sid=?", [(sid,)])
