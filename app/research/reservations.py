"""Machine-readable reservations of text and data mining (section 44b UrhG, TDM Reservation Protocol).

A rule in /.well-known/tdmrep.json prevents the request. The header `tdm-reservation: 1` and the meta tag of the same name
are only visible afterwards; then the body is dropped at once.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from app.discovery.http import ROBOTS_MAX_BYTES, ROBOTS_TTL_HOURS, DiscoveryInterrupted, FetchError, PoliteHttp, TooSlow

TDMREP_PATH = "/.well-known/tdmrep.json"
MAX_RULES = 1000
FILE_REASON = "text and data mining reserved (tdmrep.json)"
ROBOTS_REASON = "text and data mining reserved (robots.txt)"
# Publishers write the reservation as a sentence into robots.txt, others use the "Content-Signal" line.
_IN_ROBOTS = re.compile(
    r"\b44\s*b\b|\btext[\s\-]*(?:und|and|&|\+)?[\s\-]*data[\s\-]*mining|\btdm\b|^\s*content-signal:[^\n]*\bai-input\s*=\s*no", re.IGNORECASE | re.MULTILINE)


class Reserved(FetchError):
    """The owner reserved text and data mining for this page."""


class ReservationsUnreadable(FetchError):
    """The site did not answer whether it reserves anything, so nothing may be fetched. This may be over soon."""


def _is_one(value: object) -> bool:
    return value is True or str(value).strip() == "1"


def reserved_by_header(headers: dict[str, str]) -> bool:
    # A server and the application behind it may both send the header, which arrives as "1, 1".
    return any(_is_one(value) for value in headers.get("tdm-reservation", "").split(","))


@dataclass(frozen=True)
class Rule:
    """A reserved location, like in robots.txt: a beginning of the path, "*" for anything, "$" for the end.

    Searched piece by piece instead of with a regular expression, which many "*" in a hostile file would stall.
    """

    pieces: tuple[str, ...]
    to_the_end: bool

    @classmethod
    def parse(cls, location: str) -> Rule:
        return cls(tuple(unquote(piece) for piece in location.removesuffix("$").split("*")), location.endswith("$"))

    def matches(self, path: str) -> bool:
        path = unquote(path)  # "/über-uns" and "/%C3%BCber-uns" are one address
        first, *others = self.pieces
        if not path.startswith(first):
            return False
        if not others:
            return not self.to_the_end or path == first
        position, last = len(first), others.pop()
        for piece in others:
            found = path.find(piece, position)
            if found < 0:
                return False
            position = found + len(piece)
        if self.to_the_end:
            return len(path) - len(last) >= position and path.endswith(last)
        return path.find(last, position) >= 0


def parse_rules(text: str) -> list[Rule]:
    """The reserved locations. Any matching rule counts, also if another one permits: the stricter reading."""
    try:
        rules = json.loads(text.lstrip("\ufeff"))
    except (ValueError, RecursionError):
        return []
    rules = rules if isinstance(rules, list) else [rules]
    return [
        Rule.parse(str(rule.get("location") or "/")) for rule in rules[:MAX_RULES]
        if isinstance(rule, dict) and _is_one(rule.get("tdm-reservation"))
    ]


def _any_matches(rules: list[Rule], url: str) -> bool:
    parts = urlsplit(url)
    path = ((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))[:2000]
    return any(rule.matches(path) for rule in rules)


class Reservations:
    def __init__(self, http: PoliteHttp, provider: str, *, read_robots: bool = False) -> None:
        """`read_robots` also honours a reservation written as a sentence into robots.txt, as newspapers do."""
        self._http, self._provider, self._read_robots = http, provider, read_robots
        self._rules: dict[str, tuple[float, list[Rule] | None]] = {}
        self._robots: dict[str, bool] = {}
        self._lock = threading.Lock()

    def check(self, url: str) -> None:
        """Raises Reserved if the site's own file reserves this address."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        with self._lock:
            known = self._rules.get(origin)
        if known is None or time.monotonic() - known[0] > ROBOTS_TTL_HOURS * 3600:
            known = time.monotonic(), self._load(origin)
            with self._lock:
                self._rules[origin] = known
                self._robots.pop(origin, None)
        if known[1] is None:
            raise ReservationsUnreadable("tdmrep.json could not be read", url=url)
        if _any_matches(known[1], url):
            raise Reserved(FILE_REASON, url=url)
        if self._read_robots and self._reserved_in_robots(origin):
            raise Reserved(ROBOTS_REASON, url=url)

    def already_known(self, url: str) -> bool:
        """Whether a file that was read before reserves this address. Sends no request."""
        parts = urlsplit(url)
        with self._lock:
            known = self._rules.get(f"{parts.scheme}://{parts.netloc}".lower())
        return known is not None and _any_matches(known[1] or [], url)

    def _reserved_in_robots(self, origin: str) -> bool:
        with self._lock:
            known = self._robots.get(origin)
        if known is None:
            try:  # read a moment ago to check the address, so normally the cache answers
                text = self._http.get(
                    origin + "/robots.txt", provider=self._provider, timeout=8, max_retries=0, ttl_hours=ROBOTS_TTL_HOURS,
                    max_bytes=ROBOTS_MAX_BYTES, max_seconds=20, truncate=True).text
            except FetchError as exc:
                if exc.status_code not in (404, 410):
                    raise ReservationsUnreadable("robots.txt could not be read", url=origin) from exc
                text = ""
            known = bool(_IN_ROBOTS.search(text))
            with self._lock:
                self._robots[origin] = known
        return known

    def _load(self, origin: str) -> list[Rule] | None:
        """The rules, or None if the server failed to answer."""
        pause = max(self._http.config.default_min_interval_seconds, self._http.crawl_delay(origin + "/"))
        try:
            answer = self._http.get(
                origin + TDMREP_PATH, provider=self._provider, timeout=8, max_retries=1, ttl_hours=ROBOTS_TTL_HOURS,
                min_interval=pause, max_bytes=1_000_000, max_seconds=20,
            )
        except DiscoveryInterrupted:
            raise
        except FetchError as exc:
            if isinstance(exc, TooSlow) or exc.status_code is None or exc.status_code == 429 or exc.status_code >= 500:
                return None
            return []  # almost every site: there is no such file
        return parse_rules(answer.text)
