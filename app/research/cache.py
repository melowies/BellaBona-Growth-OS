"""The answer cache of the research engine. It keeps robots.txt and tdmrep.json in full, and no page bodies."""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlsplit

from app.db.base import utc_now
from app.discovery.responses import FetchResult
from app.research.reservations import TDMREP_PATH
from app.research.store import ResearchStore

_RULE_FILES = ("/robots.txt", TDMREP_PATH)


class ResearchCache:
    def __init__(self, store: ResearchStore) -> None:
        self._store = store

    def get(self, key: str, ttl_hours: float) -> FetchResult | None:
        rows = self._store.query("SELECT * FROM http_cache WHERE key = ? AND body IS NOT NULL", (key,))
        if not rows or utc_now() - datetime.fromisoformat(rows[0]["fetched_at"]) > timedelta(hours=ttl_hours):
            return None
        row = rows[0]
        return FetchResult(
            url=row["final_url"], status_code=row["status_code"], text=row["body"], from_cache=True,
            content_type=row["content_type"], attempts=0,
        )

    def put(self, key: str, url: str, result: FetchResult) -> None:
        if urlsplit(url).path not in _RULE_FILES:
            return
        now = utc_now().isoformat(timespec="seconds")
        with self._store.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO http_cache (key, url, final_url, status_code, content_type, body, fetched_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, url, result.url, result.status_code, result.content_type, result.text, now),
            )
