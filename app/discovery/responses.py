"""Answers of the HTTP client and where they are kept."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from app.db.base import utc_now
from app.db.models.discovery import HttpCacheEntry

MAX_BODY_CHARS = 6_000_000
_META_CHARSET = re.compile(rb"<meta[^>]{0,200}?charset\s*=\s*[\"']?\s*([\w\-]{2,30})", re.IGNORECASE)


@dataclass
class FetchResult:
    url: str  # the final address after redirects
    status_code: int
    text: str
    from_cache: bool = False
    content_type: str | None = None
    attempts: int = 1
    content: bytes = b""  # empty for cached results
    headers: dict[str, str] = field(default_factory=dict)  # lower-case names
    fetched_at: datetime | None = None  # when a cached answer was originally fetched

    @property
    def not_modified(self) -> bool:
        return self.status_code == 304


class ResponseCache(Protocol):
    """Where answers are kept. `get` returns None for everything it cannot answer completely."""

    def get(self, key: str, ttl_hours: float) -> FetchResult | None: ...

    def put(self, key: str, url: str, result: FetchResult) -> None: ...


class DatabaseCache:
    """Full answers in the application database. It keeps the requested address, not the final one."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get(self, key: str, ttl_hours: float) -> FetchResult | None:
        with self._session_factory() as session:
            entry = session.get(HttpCacheEntry, key)
            if entry is None or utc_now() - entry.fetched_at > timedelta(hours=ttl_hours):
                return None
            return FetchResult(
                url=entry.url, status_code=entry.status_code, text=entry.body, from_cache=True,
                content_type=entry.content_type, attempts=0, fetched_at=entry.fetched_at,
            )

    def put(self, key: str, url: str, result: FetchResult) -> None:
        if len(result.text) > MAX_BODY_CHARS:
            return
        with self._session_factory() as session:
            entry = session.get(HttpCacheEntry, key)
            if entry is None:
                entry = HttpCacheEntry(key=key, url=url[:2000])
                session.add(entry)
            entry.status_code, entry.body, entry.content_type, entry.fetched_at = (
                result.status_code, result.text, result.content_type, utc_now(),
            )
            session.commit()


def decode_body(content: bytes, content_type: str | None) -> str:
    """Text of a body: charset of the header, else byte order mark, else the page's own meta tag, else UTF-8."""
    declared = re.search(r"charset\s*=\s*[\"']?([\w\-]+)", content_type or "", re.IGNORECASE)
    if declared:
        charset = declared.group(1)
    elif content.startswith(b"\xef\xbb\xbf"):
        charset = "utf-8-sig"
    elif content.startswith((b"\xff\xfe", b"\xfe\xff")):
        charset = "utf-16"
    else:
        meta = _META_CHARSET.search(content[:4096])
        charset = meta.group(1).decode("ascii") if meta else "utf-8"
    try:
        return content.decode(charset, errors="replace")
    except (LookupError, UnicodeError, ValueError):  # unknown name, or one that is no text encoding
        return content.decode("utf-8", errors="replace")
