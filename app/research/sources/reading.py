"""Reading one page of a website: what may go wrong, and what it means."""

from __future__ import annotations

from urllib.parse import urlsplit

from app.discovery.http import AddressBlocked, FetchError, RobotsDisallowed, RobotsUnreadable, TooLarge
from app.research.markup import PageContent
from app.research.reservations import ReservationsUnreadable, Reserved
from app.research.sources.base import BLOCKED, BROKEN, OTHER_SITE, RESERVED, TOO_LARGE, UNREACHABLE

MIN_TEXT = 40
SHORT_PAUSE_SECONDS = 30  # a job repeats a silent site after this time at the earliest


class OtherSite(FetchError):
    """The address belongs to somebody else's website."""


READING_ERRORS = (FetchError, ValueError, LookupError, RecursionError)  # a malformed page must not cost the others


def failure(exc: Exception) -> tuple[str, str, bool]:
    """Status of the document, the reason, and whether the page may be readable soon."""
    if isinstance(exc, Reserved):
        return RESERVED, str(exc), False
    if isinstance(exc, OtherSite):
        return OTHER_SITE, f"{exc}: {urlsplit(exc.url).hostname}", False
    if isinstance(exc, ReservationsUnreadable):
        return BLOCKED, str(exc), True
    if isinstance(exc, (RobotsDisallowed, AddressBlocked)):
        return BLOCKED, str(exc), isinstance(exc, RobotsUnreadable)
    if isinstance(exc, TooLarge):
        return TOO_LARGE, str(exc), False
    if isinstance(exc, FetchError):
        pause = exc.retry_after or 0
        if pause > SHORT_PAUSE_SECONDS:  # the site wants to be left alone for longer: not asked again in this job
            return UNREACHABLE, f"{exc}, asks to wait {pause:.0f} seconds", False
        return UNREACHABLE, str(exc), exc.status_code is None or exc.status_code == 429 or exc.status_code >= 500
    return BROKEN, f"page could not be processed ({type(exc).__name__})", False


def is_binary(content: bytes) -> bool:
    return b"\0" in content[:1024] and not content.startswith((b"\xff\xfe", b"\xfe\xff"))


def is_readable(content: PageContent) -> bool:
    """Not only a frame that asks for JavaScript."""
    return len(content.text) >= MIN_TEXT and not (len(content.text) < 300 and "javascript" in content.text.lower())
