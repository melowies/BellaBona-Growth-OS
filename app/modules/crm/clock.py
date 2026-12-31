"""German local time without a time zone package: Windows has none, and the rule of the EU is short."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _last_sunday(year: int, month: int) -> datetime:
    """01:00 UTC on the last Sunday of March or October, when the clocks change."""
    last = datetime(year, month, 31, 1, tzinfo=timezone.utc)
    return last - timedelta(days=(last.weekday() + 1) % 7)


def to_berlin(value: datetime) -> datetime:
    utc = value.astimezone(timezone.utc)
    summer = _last_sunday(utc.year, 3) <= utc < _last_sunday(utc.year, 10)
    return utc.astimezone(timezone(timedelta(hours=2 if summer else 1)))


def from_berlin(value: datetime) -> datetime:
    """The UTC time of a German clock time. A value that names its own zone keeps it."""
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    winter = value.replace(tzinfo=timezone(timedelta(hours=1)))
    offset = to_berlin(winter - timedelta(hours=1)).utcoffset()
    return value.replace(tzinfo=timezone(offset)).astimezone(timezone.utc)


def due_in(days: int, now: datetime) -> datetime:
    """17:00 in Germany after so many days, moved to Monday from a weekend."""
    day = to_berlin(now).replace(tzinfo=None) + timedelta(days=days)
    day += timedelta(days=max(0, 7 - day.weekday()) if day.weekday() > 4 else 0)
    return from_berlin(day.replace(hour=17, minute=0, second=0, microsecond=0))
