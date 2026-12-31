"""Polite HTTP client for public data sources.

Features (all exercised by tests with a mock transport):
  * per-host rate limiting (minimum interval between requests),
  * request timeouts,
  * retry with exponential backoff on transport errors, 429 and 5xx (honouring Retry-After),
  * a persistent response cache, by default in the application database,
  * robots.txt compliance for crawled websites, with wildcards, longest match and Crawl-delay,
  * redirects followed by hand: every hop is checked for its address and, for crawled pages, for robots.txt,
  * only public addresses, see app/discovery/netguard.py,
  * bodies read in pieces and dropped when they exceed their limit,
  * request statistics so a discovery run can report failed requests per source.

No authentication, CAPTCHA or access-control bypass is attempted anywhere.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from protego import Protego
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import utc_now
from app.discovery.config import HttpConfig
from app.discovery.netguard import AddressGuard, AddressNotAllowed, guarded_client, limited
from app.discovery.responses import DatabaseCache, FetchResult, ResponseCache, decode_body

ROBOTS_TTL_HOURS = 24
ROBOTS_MAX_BYTES = 512_000  # RFC 9309 asks for at least 500 KiB; what lies beyond is ignored
MAX_RETRY_AFTER_SECONDS = 120.0
MAX_PAGE_BYTES = 6_000_000
MAX_API_BYTES = 100_000_000
PAGE_SECONDS = 60.0
MAX_REDIRECTS = 5
MAX_CRAWL_DELAY_SECONDS = 30.0
_REDIRECTS = (301, 302, 303, 307, 308)
_CODINGS = {"gzip", "x-gzip", "deflate", "identity", ""}


class DiscoveryInterrupted(Exception):
    """Raised when the run was cancelled while waiting on the network."""


class FetchError(Exception):
    """A request failed after all retries."""

    def __init__(self, message: str, *, url: str, status_code: int | None = None, attempts: int = 0, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after  # seconds, as the last answer asked for
        self.url = url
        self.status_code = status_code
        self.attempts = attempts


class RobotsDisallowed(FetchError):
    """robots.txt forbids fetching this URL for our user agent."""


class RobotsUnreadable(RobotsDisallowed):
    """robots.txt could not be read, so nothing may be fetched. Unlike a denial this may be over soon."""


class AddressBlocked(FetchError):
    """The address is not on the public web, or uses a scheme or port we do not request."""


class RedirectRefused(FetchError):
    """A redirect we do not follow."""


class TooSlow(FetchError):
    """The answer was not complete within its time."""


class TooLarge(FetchError):
    """The body exceeds its limit and was dropped."""


@dataclass(frozen=True)
class _PageRules:
    """Extra rules for pages of websites, as opposed to answers of a data provider."""

    provider: str
    check: Callable[[str], None] | None  # called for every hop, raises FetchError to refuse it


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
        cache: ResponseCache | None = None,
        guard: AddressGuard | None = None,
        one_per_host: bool = False,
    ) -> None:
        """`one_per_host`: threads that share this client never have two requests open at the same host."""
        self.config = config
        self._session_factory = session_factory
        self._cache = cache or (DatabaseCache(session_factory) if session_factory is not None else None)
        self._guard = guard or AddressGuard()
        self._client = client or guarded_client(config.user_agent, self._guard)
        self._owns_client = client is None
        self._sleep = sleep
        self._clock = clock
        self._should_stop = should_stop or (lambda: False)
        self._jitter = jitter
        self._lock = threading.RLock()
        self._next_slot: dict[str, float] = {}
        self._host_locks: dict[str, threading.Lock] | None = {} if one_per_host else None
        self._robots: dict[str, tuple[float, Protego | None]] = {}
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

    @contextmanager
    def _host_to_itself(self, address: str) -> Iterator[None]:
        if self._host_locks is None:
            yield
            return
        host = (urlsplit(address).hostname or "").removeprefix("www.")
        with self._lock:
            lock = self._host_locks.setdefault(host, threading.Lock())
        while not lock.acquire(timeout=0.25):
            if self._should_stop():
                raise DiscoveryInterrupted()
        try:
            yield
        finally:
            lock.release()

    @staticmethod
    def cache_key(method: str, url: str, params: dict | None, body: object | None) -> str:
        raw = json.dumps(
            [method.upper(), url, sorted((params or {}).items()), body if body is not None else ""],
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def saved(self, method: str, url: str, *, params: dict | None = None, data: dict | None = None) -> FetchResult | None:
        """The last stored answer of a request, however old. For a fallback that says so; never for live results."""
        if self._cache is None:
            return None
        return self._cache.get(self.cache_key(method, url, params, data), 24 * 3650)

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
        max_bytes: int | None = None,
        max_seconds: float | None = None,
        truncate: bool = False,
        page_rules: _PageRules | None = None,
    ) -> FetchResult:
        """Perform a request with rate limiting, caching and retries. Raises FetchError on failure.

        `max_bytes` counts after decompression. `max_seconds` limits one request from the
        connection to the end of the body; every redirect is a request of its own.
        """
        stats = self.stats_for(provider)
        ttl = self.config.cache_ttl_hours if ttl_hours is None else ttl_hours
        key = self.cache_key(method, url, params, data)
        use_cache = cache and self._cache is not None
        if use_cache and ttl > 0:
            hit = self._cache.get(key, ttl)
            if hit is not None:
                with self._lock:
                    self.stats.cache_hits += 1
                    stats.cache_hits += 1
                return hit

        interval = self.config.default_min_interval_seconds if min_interval is None else min_interval
        retries = self.config.max_retries if max_retries is None else max_retries
        last_error = "unknown error"
        last_status: int | None = None
        for attempt in range(retries + 1):
            if self._should_stop():
                raise DiscoveryInterrupted()
            retry_after: float | None = None
            try:
                response, content = self._exchange(
                    method, url, params=params, data=data, headers=headers, timeout=timeout or self.config.timeout_seconds,
                    interval=interval, stats=stats, max_bytes=max_bytes or MAX_API_BYTES, max_seconds=max_seconds,
                    truncate=truncate, rules=page_rules,
                )
                last_status = response.status_code
                if response.status_code in (429, 502, 503, 504) or response.status_code >= 500:
                    last_error = f"HTTP {response.status_code}"
                    retry_after = _retry_after(response.headers.get("Retry-After", ""))
                    if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
                        if page_rules is not None:  # a website asks for a longer break: respect it
                            break
                        retry_after = MAX_RETRY_AFTER_SECONDS
                elif response.status_code < 400 or response.status_code in accept_statuses:
                    ctype = response.headers.get("content-type")
                    result = FetchResult(
                        url=str(response.url), status_code=response.status_code, text=decode_body(content, ctype),
                        content_type=ctype, attempts=attempt + 1, content=content,
                        headers={name.lower(): value for name, value in response.headers.items()},
                    )
                    if use_cache and response.status_code < 400 and not result.not_modified:
                        self._cache.put(key, url, result)
                    return result
                else:
                    # 4xx other than 429: retrying will not help.
                    last_error = f"HTTP {response.status_code}"
                    break
            except FetchError as exc:  # refused, not failed: a retry changes nothing
                if not isinstance(exc, RobotsDisallowed):
                    self._count_failure(stats, str(exc), url)
                raise
            except AddressNotAllowed as exc:
                self._count_failure(stats, str(exc), url)
                raise AddressBlocked(str(exc), url=url, attempts=attempt + 1) from exc
            except (httpx.InvalidURL, UnicodeError) as exc:
                self._count_failure(stats, "invalid address", url)
                raise AddressBlocked("invalid address", url=url, attempts=attempt + 1) from exc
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
        self._count_failure(stats, last_error, url)
        raise FetchError(last_error, url=url, status_code=last_status, attempts=retries + 1, retry_after=retry_after)

    def _count_failure(self, stats: HttpStats, error: str, url: str) -> None:
        with self._lock:
            self.stats.failures += 1
            stats.failures += 1
            if len(stats.errors) < 20:
                stats.errors.append(f"{error} for {url[:120]}")

    def _exchange(
        self, method: str, url: str, *, params: dict | None, data: dict | None, headers: dict[str, str] | None, timeout: float,
        interval: float, stats: HttpStats, max_bytes: int, max_seconds: float | None, truncate: bool, rules: _PageRules | None,
    ) -> tuple[httpx.Response, bytes]:
        """One attempt: the request, its redirects and the body of the last answer."""
        self._guard.check_url(url)  # before httpx sees it
        request = self._client.build_request(
            method, url, params=params, data=data, timeout=timeout,
            headers={"Accept-Encoding": "gzip, deflate", **(headers or {})},
        )
        for hop in range(MAX_REDIRECTS + 1):
            address = str(request.url)
            self._guard.check_url(address)
            pause = interval
            if rules is not None:
                if rules.check is not None:  # first, so that a refused host is not even asked for its robots.txt
                    rules.check(address)
                self.require_robots(address, provider=rules.provider)
                pause = max(interval, self.crawl_delay(address))
            with self._host_to_itself(address):
                self._wait_for_slot(urlsplit(address).netloc.lower(), pause)
                if self._should_stop():
                    raise DiscoveryInterrupted()
                with self._lock:
                    self.stats.requests += 1
                    stats.requests += 1
                deadline = None if max_seconds is None else time.monotonic() + max_seconds
                try:
                    with limited(lambda: self._seconds_left(deadline, address)):
                        response = self._client.send(request, stream=True, follow_redirects=False)
                        try:
                            if response.status_code in _REDIRECTS and response.next_request is not None:
                                request = response.next_request
                                continue
                            content = b"" if response.status_code >= 400 else self._read_body(
                                response, address, max_bytes, truncate, deadline)
                            return response, content
                        finally:
                            response.close()
                except httpx.TimeoutException:
                    # The end of the whole time is no reason to try again. The clock of Windows moves in steps of 16 ms.
                    if deadline is not None and time.monotonic() > deadline - 0.05:
                        raise TooSlow("answer took too long", url=address) from None
                    raise
        raise RedirectRefused(f"more than {MAX_REDIRECTS} redirects", url=url)

    def _seconds_left(self, deadline: float | None, url: str) -> float | None:
        """For one request. Raises when its time is over or the run was stopped."""
        if self._should_stop():
            raise DiscoveryInterrupted()
        if deadline is None:
            return None
        left = deadline - time.monotonic()
        if left <= 0:
            raise TooSlow("answer took too long", url=url)
        return left

    def _read_body(self, response: httpx.Response, url: str, max_bytes: int, truncate: bool, deadline: float | None) -> bytes:
        # Nested codings multiply, so a small body could unpack to any size. One coding gives at most a thousandfold of
        # one network chunk before the limit is checked.
        coding = response.headers.get("content-encoding", "").strip().lower()
        if coding not in _CODINGS:
            raise FetchError(f"unexpected content encoding '{coding[:40]}'", url=url, status_code=response.status_code)
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > max_bytes:
                if truncate:
                    return bytes(body[:max_bytes])
                raise TooLarge(f"larger than {max_bytes / 1_000_000:g} MB", url=url, status_code=response.status_code)
            self._seconds_left(deadline, url)
        return bytes(body)

    def get(self, url: str, **kwargs) -> FetchResult:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> FetchResult:
        return self.request("POST", url, **kwargs)

    # ------------------------------------------------------------------- robots
    def _robots_for(self, url: str, provider: str) -> Protego | None:
        """The parsed robots.txt of a site, or None if it could not be read, which means: do not fetch."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        now = self._clock()
        with self._lock:
            cached = self._robots.get(origin)
        if cached is not None and now - cached[0] <= ROBOTS_TTL_HOURS * 3600:
            return cached[1]
        parser: Protego | None
        try:
            result = self.get(
                origin + "/robots.txt",
                provider=provider,
                min_interval=self.config.default_min_interval_seconds,
                timeout=8,
                accept_statuses=(401, 403, 404, 410),
                max_retries=1,
                ttl_hours=min(self.config.cache_ttl_hours, ROBOTS_TTL_HOURS),
                max_bytes=ROBOTS_MAX_BYTES,
                max_seconds=PAGE_SECONDS,
                truncate=True,
            )
            if result.status_code in (401, 403):
                parser = Protego.parse("User-agent: *\nDisallow: /")
            elif result.status_code >= 400:
                parser = Protego.parse("")
            else:
                parser = Protego.parse(result.text.lstrip("\ufeff"))
        except DiscoveryInterrupted:
            raise
        except Exception:  # unavailable (server error, timeout) or unreadable: be conservative
            parser = None
        with self._lock:
            self._robots[origin] = (now, parser)
        return parser

    @property
    def _agent(self) -> str:
        return self.config.user_agent.split("/")[0]

    def robots_allows(self, url: str, *, provider: str = "http") -> bool:
        """Whether robots.txt permits our user agent to fetch `url`. Unreachable robots.txt (5xx) = deny."""
        parser = self._robots_for(url, provider)
        allowed = (
            parser is not None and parser.can_fetch(url, self._agent) and parser.can_fetch(url, "*")
            and self.crawl_delay(url, provider=provider) <= MAX_CRAWL_DELAY_SECONDS
        )
        if not allowed:
            with self._lock:
                self.stats.robots_blocked += 1
                self.stats_for(provider).robots_blocked += 1
        return allowed

    def require_robots(self, url: str, *, provider: str = "http") -> None:
        """Raises RobotsDisallowed with the reason unless `url` may be fetched."""
        if self.robots_allows(url, provider=provider):
            return
        if self._robots_for(url, provider) is None:
            raise RobotsUnreadable("robots.txt could not be read", url=url)
        reason = "blocked by robots.txt"
        if self.crawl_delay(url, provider=provider) > MAX_CRAWL_DELAY_SECONDS:
            reason = f"robots.txt asks for more than {MAX_CRAWL_DELAY_SECONDS:g} seconds between requests"
        raise RobotsDisallowed(reason, url=url)

    def forget_unreadable_robots(self) -> None:
        """Ask again for every robots.txt that could not be read, instead of keeping that answer for a day."""
        with self._lock:
            self._robots = {origin: entry for origin, entry in self._robots.items() if entry[1] is not None}

    def crawl_delay(self, url: str, *, provider: str = "http") -> float:
        """Seconds between two requests that robots.txt asks for, 0 if it says nothing."""
        parser = self._robots_for(url, provider)
        if parser is None:
            return 0.0
        return max(float(parser.crawl_delay(self._agent) or 0), float(parser.crawl_delay("*") or 0))

    def sitemaps(self, url: str, *, provider: str = "http") -> list[str]:
        parser = self._robots_for(url, provider)
        return list(parser.sitemaps) if parser is not None else []

    def get_if_allowed(
        self, url: str, *, provider: str, check: Callable[[str], None] | None = None, max_bytes: int = MAX_PAGE_BYTES,
        max_seconds: float = PAGE_SECONDS, **kwargs,
    ) -> FetchResult:
        """Fetch a page of a website. robots.txt, the address and `check` are applied to the page and to every redirect."""
        self.require_robots(url, provider=provider)
        return self.get(
            url, provider=provider, max_bytes=max_bytes, max_seconds=max_seconds, page_rules=_PageRules(provider, check), **kwargs,
        )


def _retry_after(header: str) -> float | None:
    """Seconds from a Retry-After header, which holds a number or a date."""
    if re.fullmatch(r"\s*[0-9]{1,9}\s*", header):
        return float(header)
    try:
        return max(0.0, (parsedate_to_datetime(header) - utc_now()).total_seconds())
    except (TypeError, ValueError):
        return None
