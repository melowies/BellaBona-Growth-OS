"""Polite HTTP client for public data sources.

Features (all exercised by tests with a mock transport):
  * per-host rate limiting (minimum interval between requests),
  * request timeouts,
  * retry with exponential backoff on transport errors, 429 and 5xx (honouring Retry-After),
  * a persistent response cache in the application database,
  * robots.txt compliance for crawled websites,
  * request statistics so a discovery run can report failed requests per source.

No authentication, CAPTCHA or access-control bypass is attempted anywhere.
"""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import utc_now
from app.db.models.discovery import HttpCacheEntry
from app.discovery.config import HttpConfig

ROBOTS_TTL_HOURS = 24
MAX_RETRY_AFTER_SECONDS = 120.0
MAX_BODY_CHARS = 6_000_000


class DiscoveryInterrupted(Exception):
    """Raised when the run was cancelled while waiting on the network."""


class FetchError(Exception):
    """A request failed after all retries."""

    def __init__(self, message: str, *, url: str, status_code: int | None = None, attempts: int = 0):
        super().__init__(message)
        self.url = url
        self.status_code = status_code
        self.attempts = attempts


class RobotsDisallowed(FetchError):
    """robots.txt forbids fetching this URL for our user agent."""


@dataclass
class FetchResult:
    url: str
    status_code: int
    text: str
    from_cache: bool = False
    content_type: str | None = None
    attempts: int = 1


@dataclass
class HttpStats:
    requests: int = 0
    cache_hits: int = 0
    retries: int = 0
    failures: int = 0
    robots_blocked: int = 0
    errors: list[str] = field(default_factory=list)

    def snapshot(self) -> dict[str, int]:
        return {
            "requests": self.requests,
            "cache_hits": self.cache_hits,
            "retries": self.retries,
            "failures": self.failures,
            "robots_blocked": self.robots_blocked,
        }


class PoliteHttp:
    def __init__(
        self,
        config: HttpConfig,
        *,
        session_factory: sessionmaker[Session] | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        should_stop: Callable[[], bool] | None = None,
        jitter: bool = True,
    ) -> None:
        self.config = config
        self._session_factory = session_factory
        self._client = client or httpx.Client(follow_redirects=True, headers={"User-Agent": config.user_agent})
        self._owns_client = client is None
        self._sleep = sleep
        self._clock = clock
        self._should_stop = should_stop or (lambda: False)
        self._jitter = jitter
        self._lock = threading.RLock()
        self._next_slot: dict[str, float] = {}
        self._robots: dict[str, tuple[float, RobotFileParser | None]] = {}
        self.stats = HttpStats()
        self._per_provider: dict[str, HttpStats] = {}

    # ------------------------------------------------------------------ helpers
    def stats_for(self, provider: str) -> HttpStats:
        with self._lock:
            return self._per_provider.setdefault(provider, HttpStats())

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _interruptible_sleep(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 0:
            if self._should_stop():
                raise DiscoveryInterrupted()
            step = min(0.25, remaining)
            self._sleep(step)
            remaining -= step
        if self._should_stop():
            raise DiscoveryInterrupted()

    def _wait_for_slot(self, host: str, min_interval: float) -> None:
        if min_interval <= 0:
            return
        with self._lock:
            now = self._clock()
            slot = max(self._next_slot.get(host, 0.0), now)
            self._next_slot[host] = slot + min_interval
        delay = slot - now
        if delay > 0:
            self._interruptible_sleep(delay)

    @staticmethod
    def cache_key(method: str, url: str, params: dict | None, body: object | None) -> str:
        raw = json.dumps(
            [method.upper(), url, sorted((params or {}).items()), body if body is not None else ""],
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # -------------------------------------------------------------------- cache
    def _cache_get(self, key: str, ttl_hours: float) -> FetchResult | None:
        if self._session_factory is None or ttl_hours <= 0:
            return None
        with self._session_factory() as session:
            entry = session.get(HttpCacheEntry, key)
            if entry is None:
                return None
            if utc_now() - entry.fetched_at > timedelta(hours=ttl_hours):
                return None
            return FetchResult(
                url=entry.url,
                status_code=entry.status_code,
                text=entry.body,
                from_cache=True,
                content_type=entry.content_type,
                attempts=0,
            )

    def _cache_put(self, key: str, url: str, status: int, text: str, content_type: str | None) -> None:
        if self._session_factory is None or len(text) > MAX_BODY_CHARS:
            return
        with self._session_factory() as session:
            entry = session.get(HttpCacheEntry, key)
            if entry is None:
                session.add(
                    HttpCacheEntry(
                        key=key, url=url[:2000], status_code=status, body=text, content_type=content_type,
                        fetched_at=utc_now(),
                    )
                )
            else:
                entry.status_code, entry.body, entry.content_type, entry.fetched_at = (
                    status, text, content_type, utc_now(),
                )
            session.commit()

    # ------------------------------------------------------------------ request
    def request(
        self,
        method: str,
        url: str,
        *,
        provider: str = "http",
        params: dict | None = None,
        data: dict | None = None,
        headers: dict[str, str] | None = None,
        min_interval: float | None = None,
        timeout: float | None = None,
        cache: bool = True,
        ttl_hours: float | None = None,
        accept_statuses: tuple[int, ...] = (),
        max_retries: int | None = None,
        deadline: float | None = None,
    ) -> FetchResult:
        """Perform a request with rate limiting, caching and retries. Raises FetchError on failure."""
        stats = self.stats_for(provider)
        ttl = self.config.cache_ttl_hours if ttl_hours is None else ttl_hours
        key = self.cache_key(method, url, params, data)
        if cache:
            hit = self._cache_get(key, ttl)
            if hit is not None:
                with self._lock:
                    self.stats.cache_hits += 1
                    stats.cache_hits += 1
                return hit

        host = urlsplit(url).netloc.lower()
        interval = self.config.default_min_interval_seconds if min_interval is None else min_interval
        retries = self.config.max_retries if max_retries is None else max_retries
        last_error = "unknown error"
        last_status: int | None = None
        for attempt in range(retries + 1):
            if self._should_stop():
                raise DiscoveryInterrupted()
            self._wait_for_slot(host, interval)
            with self._lock:
                self.stats.requests += 1
                stats.requests += 1
            retry_after: float | None = None
            try:
                response = self._client.request(
                    method, url, params=params, data=data, headers=headers,
                    timeout=timeout or self.config.timeout_seconds,
                )
                last_status = response.status_code
                if response.status_code in (429, 502, 503, 504) or response.status_code >= 500:
                    last_error = f"HTTP {response.status_code}"
                    header = response.headers.get("Retry-After", "")
                    if header.isdigit():
                        retry_after = min(float(header), MAX_RETRY_AFTER_SECONDS)
                elif response.status_code < 400 or response.status_code in accept_statuses:
                    text = response.text
                    ctype = response.headers.get("content-type")
                    if cache and response.status_code < 400:
                        self._cache_put(key, url, response.status_code, text, ctype)
                    return FetchResult(
                        url=str(response.url), status_code=response.status_code, text=text,
                        content_type=ctype, attempts=attempt + 1,
                    )
                else:
                    # 4xx other than 429: retrying will not help.
                    last_error = f"HTTP {response.status_code}"
                    break
            except httpx.TimeoutException:
                last_error = "timeout"
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"[:200]
            if attempt < retries:
                with self._lock:
                    self.stats.retries += 1
                    stats.retries += 1
                delay = min(self.config.backoff_base_seconds * (2**attempt), self.config.backoff_max_seconds)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                if self._jitter:
                    delay += random.uniform(0, delay * 0.25)
                if deadline is not None and time.monotonic() + delay > deadline:
                    last_error += " (retry would exceed the provider time budget)"
                    break
                self._interruptible_sleep(delay)
        with self._lock:
            self.stats.failures += 1
            stats.failures += 1
            if len(stats.errors) < 20:
                stats.errors.append(f"{last_error} for {url[:120]}")
        raise FetchError(last_error, url=url, status_code=last_status, attempts=retries + 1)

    def get(self, url: str, **kwargs) -> FetchResult:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> FetchResult:
        return self.request("POST", url, **kwargs)

    # ------------------------------------------------------------------- robots
    def robots_allows(self, url: str, *, provider: str = "http") -> bool:
        """Whether robots.txt permits our user agent to fetch `url`. Unreachable robots.txt (5xx) = deny."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = self._clock()
        with self._lock:
            cached = self._robots.get(origin)
        if cached is None or now - cached[0] > ROBOTS_TTL_HOURS * 3600:
            parser: RobotFileParser | None
            try:
                result = self.get(
                    origin + "/robots.txt",
                    provider=provider,
                    min_interval=self.config.default_min_interval_seconds,
                    timeout=8,
                    accept_statuses=(401, 403, 404, 410),
                    max_retries=1,
                )
                parser = RobotFileParser()
                if result.status_code in (401, 403):
                    parser.disallow_all = True
                elif result.status_code >= 400:
                    parser.allow_all = True
                else:
                    parser.parse(result.text.splitlines())
                parser.modified()
            except DiscoveryInterrupted:
                raise
            except FetchError:
                parser = None  # robots.txt unavailable (server error): be conservative
            with self._lock:
                self._robots[origin] = (now, parser)
            cached = (now, parser)
        parser = cached[1]
        if parser is None:
            return False
        agent = self.config.user_agent.split("/")[0]
        allowed = parser.can_fetch(agent, url) and parser.can_fetch("*", url)
        if not allowed:
            with self._lock:
                self.stats.robots_blocked += 1
                self.stats_for(provider).robots_blocked += 1
        return allowed

    def get_if_allowed(self, url: str, *, provider: str, **kwargs) -> FetchResult:
        if not self.robots_allows(url, provider=provider):
            raise RobotsDisallowed("blocked by robots.txt", url=url)
        return self.get(url, provider=provider, **kwargs)
