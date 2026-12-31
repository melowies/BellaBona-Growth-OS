"""What a fact is made of: a checked statement with its source (`Evidence`), how long it holds, and the fact itself.

The day to compare with is always passed in, never the clock. The day a page was read is not the date of a fact: it only
proves that the page still says it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date

from app.research.config import Intelligence
from app.research.dates import dates_in, freshness, last_day

CURRENT, AGEING, UNDATED_LIVE, UNDATED, EXPIRED, UPCOMING = "current", "ageing", "undated_live", "undated", "expired", "upcoming"
CONTESTED = "contested"
# From the most to the least telling. A fact takes the state of its best evidence.
ORDER = (CURRENT, UPCOMING, AGEING, UNDATED_LIVE, UNDATED, EXPIRED)
USABLE = frozenset({CURRENT, AGEING, UNDATED_LIVE})  # may carry an estimate or confirm a criterion

HIGH, MEDIUM, LOW = "high", "medium", "low"
SITE_HEADCOUNT = "site_headcount"  # the headcount of one site, see estimates.py
VERIFIED, ESTIMATED, UNCERTAIN, UNKNOWN = "verified", "estimated", "uncertain", "unknown"
SINGLE_SITE = "single_site"
MANUAL = "manual"  # entered or confirmed by a person in the live records
_DIRECT = frozenset({"official", "register", MANUAL})

# Pages that are kept up to date as a whole. When such a page was first published says nothing about its statements.
_STANDING = frozenset({"imprint", "team", "about", "benefits", "careers", "locations", "facts", "home", "job"})
_DATED = frozenset({"press", "report", "job"})  # their publication date is the date of what they say
_SINCE = re.compile(r"\b(?:seit|since)\W+(?:\w+\W+){0,2}$", re.IGNORECASE)


@dataclass(frozen=True)
class Evidence:
    """One finding with everything its page tells about its worth."""

    id: int  # findings.id, or research_evidence.id of the live records if `live`
    field: str
    value: str
    quotation: str
    url: str
    seen_on: date  # the last day the page was seen with this text
    kind: str = "page"
    quality: str = "official"
    publisher: str = ""  # two pages of one publisher are not independent
    text_key: str = ""  # equal for copies of one text
    published_on: str | None = None
    detail: str | None = None
    scope: str | None = None
    place: str | None = None
    site: Mapping[str, str | None] | None = None
    as_of: str | None = None
    details: Mapping[str, object] = field(default_factory=dict)
    page: int | None = None
    live: bool = False

    @property
    def order(self) -> tuple[object, ...]:
        """The same for the same content, so that the order of input never matters."""
        return self.field, self.value, self.quotation, self.url, self.live, self.id


@dataclass(frozen=True)
class Standing:
    """How far a statement holds on a given day."""

    state: str
    holds_on: str | None = None  # YYYY, YYYY-MM or YYYY-MM-DD
    basis: str | None = None  # text | published | posted | observed | entered
    since: str | None = None  # a start ("since 2015") never makes a statement old


@dataclass(frozen=True)
class Fact:
    field: str
    value: str | None
    state: str
    confidence: str | None  # high | medium | low | contested, None if nothing is known
    finding_ids: tuple[int, ...] = ()  # all findings behind it, also those that lost
    details: Mapping[str, object] = field(default_factory=dict)

    @property
    def contested(self) -> bool:
        return self.state == CONTESTED

    @property
    def usable(self) -> bool:
        return self.state in USABLE


def _starts(quotation: str) -> tuple[list[str], list[str]]:
    """(dates of the statement, dates after "since")."""
    plain = [d.value for d in dates_in(quotation)]
    with_starts = dates_in(quotation, with_starts=True)
    return plain, [d.value for d in with_starts if _SINCE.search(quotation[max(0, d.start - 40): d.start])]


def _precise(as_of: str, quotation: str) -> str:
    """"Stand: März 2026" was stored as 2026. The month counts if the quotation gives exactly one within that year."""
    finer = {d for d in _starts(quotation)[0] if d.startswith(as_of) and len(d) > len(as_of)}
    return finer.pop() if len(finer) == 1 else as_of


def _ahead(moment: str, today: date) -> bool:
    return moment > today.isoformat()[: len(moment)]


def standing(e: Evidence, today: date, config: Intelligence) -> Standing:
    plain, starts = _starts(e.quotation)
    since = starts[0] if starts else None
    if e.field == "buying_signal":
        return _signal(e, today, config, since)
    if e.field == "hiring":
        posted = e.details.get("posted_on")
        moment = str(posted) if posted else e.seen_on.isoformat()
        return Standing(freshness(moment, today, config.vacancy_validity), moment, "posted" if posted else "observed", since)
    if e.details.get("machine_readable"):
        return Standing(UNDATED)
    if e.quality == MANUAL and e.as_of:  # a person accepted a dated statement, which stays as old as it is
        return Standing(freshness(e.as_of, today, config.validity(e.field)), e.as_of, "text")
    if e.quality == MANUAL:  # a person said so on that day
        return Standing(freshness(e.seen_on.isoformat(), today, config.validity(e.field)), e.seen_on.isoformat(), "entered")
    as_of = e.as_of
    expired = bool(e.details.get("expired"))
    if as_of and as_of[:4] in {s[:4] for s in starts} - {p[:4] for p in plain}:
        as_of, expired = None, False  # "since 2015" was taken for the date of the statement
    if as_of and _ahead(as_of, today):
        return Standing(UNDATED, since=since)  # a goal or a mistake, nothing that holds today
    if as_of:
        moment = _precise(as_of, e.quotation)
        return Standing(EXPIRED if expired else freshness(moment, today, config.validity(e.field)), moment, "text", since)
    if expired:
        return Standing(EXPIRED, since=since)
    if e.published_on and e.kind in _DATED and not _ahead(e.published_on, today):
        return Standing(freshness(e.published_on, today, config.validity(e.field)), e.published_on, "published", since)
    live = e.live or e.kind in _STANDING and e.quality in _DIRECT
    return Standing(UNDATED_LIVE if live and (today - e.seen_on).days <= config.undated_live_days else UNDATED, since=since)


def _signal(e: Evidence, today: date, config: Intelligence, since: str | None) -> Standing:
    """An event without a date stays undated, also on a standing page: it may have happened years ago."""
    event, stated = e.details.get("event_date"), e.details.get("stated_on")
    planned = e.details.get("status") == "planned"
    period = config.vacancy_validity if e.detail == "relevant_vacancy" else config.signal_validity
    if event and e.details.get("date_basis") == "observed":
        event = e.seen_on.isoformat()
    moment = str(event or stated or "") or None
    if moment is None:
        return Standing(EXPIRED if e.details.get("expired") else UNDATED, since=since)
    state = freshness(moment, today, period, planned=planned and event is not None)
    return Standing(state, moment, str(e.details.get("date_basis") or "text"), since)


def best_state(states: Iterable[str]) -> str:
    return min(states, key=ORDER.index)


def confidence_of(items: Iterable[tuple[Evidence, Standing]]) -> str:
    """By rule from stored properties. What the model thinks of its own answer is not read."""
    items = list(items)
    if any(e.quality in _DIRECT and s.state in (CURRENT, UPCOMING) and not e.details.get("machine_readable") for e, s in items):
        return HIGH
    if any(e.quality in _DIRECT and s.state in (UNDATED_LIVE, AGEING) for e, s in items):
        return MEDIUM
    return MEDIUM if len(independent(e for e, s in items if s.state in (CURRENT, UPCOMING))) >= 2 else LOW


def independent(evidence: Iterable[Evidence]) -> set[str]:
    """The publishers that say it themselves. A copied text or sentence counts once, for whoever comes first."""
    texts: set[str] = set()
    publishers: set[str] = set()
    for e in sorted(evidence, key=lambda e: (e.quality not in _DIRECT, *e.order)):
        words = " ".join(re.findall(r"\w+", e.quotation.lower()))
        # The bare figure "600 Mitarbeiter" is no copied sentence.
        keys = {k for k in (e.text_key, words if len(words) >= 40 else "") if k}
        if not keys & texts:
            publishers.add(e.publisher or e.url)
        texts |= keys
    return publishers


def months_apart(earlier: str, later: str) -> int:
    """Whole months between the latest days two dates can stand for."""
    a, b = last_day(earlier), last_day(later)
    whole = (b.year - a.year) * 12 + b.month - a.month
    end_of_month = b == last_day(f"{b:%Y-%m}")
    return whole if b.day >= a.day or end_of_month else whole - 1
