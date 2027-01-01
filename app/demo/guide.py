"""The optional tour in the demo bar: seven links in the order a first visitor gets the most out of. Progress stays in the browser."""

from __future__ import annotations

import logging
from typing import Any

from starlette.requests import Request

log = logging.getLogger(__name__)

# (key, address, title, what to do there). The title and the hint are keys of app/i18n/de/demo.yaml.
STOPS = (
    ("research", "/research#top10", "The ten best companies", "Open the score of one company and see where each point comes from."),
    ("company", "/companies", "One company in detail", "The best company of the ranking: facts with their sources, and what is still unknown."),
    ("outreach", "/outreach", "Messages to that company", "Three emails and three LinkedIn messages. Choose another persona and compare. Nothing is sent."),
    ("voice", "/voice", "A practice call", "Start the call and type: We have a canteen, but the choice is too small."),
    ("creative", "/creative", "Adverts", "Make an advert of your own and look at the saved library."),
    ("lead-magnet", "/lead-magnet", "The lunch calculator", "Send an enquiry with invented details. It appears in your demo CRM."),
    ("analytics", "/analytics", "The 30-day plan", "Budget, funnel and cost per lead. This is a forecast, not a result."),
)


def best_company(app: Any, city: str | None) -> int | None:
    """Rank 1 of the city. Read once per copy of the data: every page asks for it, and the free host has little processor."""
    kept = app.state.guide_companies = getattr(app.state, "guide_companies", {})
    if city not in kept:
        try:
            kept[city] = app.state.research.best_match(city)
        except Exception:  # the tour must not take a page down; the stop then opens the company list
            log.warning("The tour has no company to link to", exc_info=True)
            return None
    return kept[city]


def stops(request: Request, city: str | None) -> list[dict[str, Any]]:
    company = best_company(request.app, city)
    here, _, number = request.url.path.strip("/").partition("/")
    if here == "companies":  # the list of companies is not the stop, a company is
        here = "company" if number else ""
    return [{"key": key, "href": f"/companies/{company}" if key == "company" and company else href, "title": title, "hint": hint, "here": key == here}
            for key, href, title, hint in STOPS]
