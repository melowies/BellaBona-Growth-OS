"""Site headcount from source-checked public statements, for the cases estimates.py leaves open.

Every result names its method, range, confidence, assumptions and sources. A count for the whole company is never
taken as the count of a site: each method that starts from one needs a second source and states what it assumes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from app.research.estimates import METHODS, Range, stated_range
from app.research.facts import ESTIMATED, LOW, MEDIUM, HIGH, SITE_HEADCOUNT, UNCERTAIN, VERIFIED, Fact

SITE_STATED, ONE_SITE, TEAM_LISTED, MAIN_SITE_SHARE = "site_stated", "single_site", "team_listed", "main_site_share"
STATED_SHARE = "stated_share"
METHOD_TEXTS = {
    SITE_STATED: "A public source states the number of people at this site.",
    ONE_SITE: "A source states the company's headcount, and another shows that it works from one site.",
    STATED_SHARE: "A source states what share of the company's people work at this site, and how many the company employs.",
    TEAM_LISTED: "The company's team page lists this many people at the site; more may work there.",
    MAIN_SITE_SHARE: "A source states the headcount of the whole company and the number of its sites, and this site is its headquarters. "
                     "The lower bound assumes the headquarters holds at least an average share.",
}
MAX_AGE_MONTHS = 48
OFFICIAL, PRESS, DIRECTORY = "official", "press", "directory"
# How a stated share is read, in percentage points around the figure: "fast die Hälfte" is 45 to 50 percent.
_SHARE = {"almost": (-5, 0), "about": (-5, 5), "exact": (0, 0), "more_than": (0, 10)}
_RANK = {OFFICIAL: 0, PRESS: 1, DIRECTORY: 2}


@dataclass(frozen=True)
class Claim:
    """One source-checked statement."""

    id: int
    field: str  # site_employees | site_share | company_employees | one_site | headquarters | listed_team
    value: str
    quotation: str
    url: str
    quality: str
    as_of: str | None  # YYYY, YYYY-MM or YYYY-MM-DD
    seen_on: date
    detail: str = ""


def _months_old(claim: Claim, today: date) -> int | None:
    if not claim.as_of:
        return None
    year, *rest = claim.as_of.split("-")
    return (today.year - int(year)) * 12 + today.month - (int(rest[0]) if rest else 6)


def _best(claims: Sequence[Claim], today: date, field: str) -> Claim | None:
    """The newest dated statement of the best source. Statements older than the limit are not used."""
    usable = [c for c in claims if c.field == field and (age := _months_old(c, today)) is not None and age <= MAX_AGE_MONTHS]
    usable += [c for c in claims if c.field == field and not c.as_of]
    return min(usable, key=lambda c: (_months_old(c, today) if c.as_of else MAX_AGE_MONTHS, _RANK[c.quality], c.id), default=None)


def _range(claim: Claim) -> Range:
    return stated_range(int(claim.value), claim.quotation)


def _confidence(claims: Sequence[Claim], today: date) -> str:
    worst = max(_RANK[c.quality] for c in claims)
    dated = all(c.as_of is None or (_months_old(c, today) or 0) <= 24 for c in claims)
    return MEDIUM if worst < _RANK[DIRECTORY] and dated else LOW


def _fact(label: str, method: str, low: int, high: int, confidence: str, claims: Sequence[Claim], base: dict[str, object],
          assumptions: Sequence[str], value: str | None = None) -> Fact:
    evidence = [{"id": c.id, "live": True, "role": "supports", "field": "employee_count", "value": c.value, "quotation": c.quotation, "url": c.url,
                 "quality": c.quality, "publisher": c.url.split("/")[2], "date": c.as_of, "state": "current" if c.as_of else "undated_live",
                 "seen_on": c.seen_on.isoformat(), "kind": "about" if c.quality == OFFICIAL else "press"} for c in claims]
    return Fact(
        SITE_HEADCOUNT, value or (str(low) if low == high else f"{low}-{high}"), label if label != VERIFIED else "current", confidence, (),
        {**base, "label": label, "low": low, "high": high, "method": method, "method_text": METHOD_TEXTS[method],
         "assumptions": list(assumptions), "notes": [], "evidence": evidence, "urls": list(dict.fromkeys(c.url for c in claims)),
         "confirmed_by_person": False})


def estimate(claims: Sequence[Claim], base: dict[str, object], minimum: int, today: date) -> Fact | None:
    """The strongest estimate the claims support, or None. `base` holds site, known_site and minimum."""
    site = _best(claims, today, "site_employees")
    if site is not None:
        r = _range(site)
        sure = site.quality == OFFICIAL
        label = VERIFIED if sure else ESTIMATED
        if r.low < minimum <= r.high:
            label = UNCERTAIN
        assumptions = [] if sure else ["The figure comes from a third party, not from the company."]
        if not site.as_of:
            assumptions.append("The source gives no date; the page said so on the day it was read.")
        confidence = HIGH if sure and site.as_of else _confidence([site], today)
        # A site cannot hold more people than the company says it employs altogether.
        own = _best([c for c in claims if c.quality == OFFICIAL], today, "company_employees")
        if not sure and own is not None and _range(own).high < minimum <= r.low:
            assumptions.append(f"The company itself states {own.value} people altogether, which contradicts this figure.")
            return _fact(UNCERTAIN, SITE_STATED, _range(own).low, r.high, LOW, [site, own], base, assumptions)
        return _fact(label, SITE_STATED, r.low, r.high, confidence, [site], base, assumptions)
    team = _best(claims, today, "listed_team")
    wide = _best(claims, today, "company_employees")
    one = _best(claims, today, "one_site")
    share = _best(claims, today, "site_share")
    if share is not None and wide is not None:  # what the company says about this site beats any assumption about it
        r, percent = _range(wide), int(share.value)
        under, over = _SHARE.get(share.detail or "about", _SHARE["about"])
        low, high = r.low * (percent + under) // 100, -(-r.high * (percent + over) // 100)
        label = ESTIMATED if low >= minimum or high < minimum else UNCERTAIN
        used = [share] if share.quotation == wide.quotation else [share, wide]
        return _fact(label, STATED_SHARE, low, high, _confidence(used, today), used, base, [
            f"The stated share is read as {percent + under} to {percent + over} percent of {r.low} to {r.high} people.",
            "A share of the company's people is not the number present on a day; some may work remotely."])
    if wide is not None and one is not None:
        r = _range(wide)
        label = ESTIMATED if r.low >= minimum or r.high < minimum else UNCERTAIN
        inferred = one.detail == "sole_address"
        assumptions = ["The website names this one address and no other site; that there is no further site is inferred." if inferred
                       else "The company brought its sites together here." if one.detail == "consolidated" else "The company has this one site.",
                       "Everybody the company employs belongs to it; some may work remotely or at clients."]
        return _fact(label, ONE_SITE, r.low, r.high, LOW if inferred else _confidence([wide, one], today), [wide, one], base, assumptions)
    if team is not None:
        n = int(team.value)
        high = _range(wide).high if wide is not None and _range(wide).high >= n else n
        label = ESTIMATED if n >= minimum else UNCERTAIN
        return _fact(label, TEAM_LISTED, n, high, _confidence([team], today), [team, *([wide] if wide else [])], base,
                     ["The people listed on the team page work at this site."])
    head = _best(claims, today, "headquarters")
    if wide is not None and head is not None:
        r = _range(wide)
        sites = int(head.value)
        low = r.low // sites
        label = ESTIMATED if low >= minimum else UNCERTAIN
        return _fact(label, MAIN_SITE_SHARE, low, r.high, LOW, [wide, head], base,
                     [f"The company has {sites} sites and this one is its headquarters.",
                      f"The headquarters holds at least an average share ({r.low} / {sites} = {low}). This is an assumption, not a published figure."])
    return None


METHODS.update({k: v for k, v in METHOD_TEXTS.items() if k not in METHODS})
