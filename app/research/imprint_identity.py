"""Whether the company's own legal notice names it at a known address. The eligibility rules accept that as identity
("a second source or the imprint"), but the notice read by research never reached the company record they are judged from.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.discovery.normalize import legal_form, normalize_street
from app.research.prospects import LiveSite
from app.research.sources.base import OK
from app.research.store import ResearchStore

_LINES_AFTER_NAME = 6  # the address stands under the name; an address further away may belong to somebody else


def names_at_address(text: str, name: str, sites: Sequence[LiveSite]) -> bool:
    """A line starts with the full registered name, and street, number and postcode of a site follow it. A name without
    a legal form is not enough, and neither is a longer name that only contains it."""
    if not legal_form(name):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    wanted = " ".join(name.split()).casefold()
    for i, line in enumerate(lines):
        if not re.match(rf"{re.escape(wanted)}(?![\w\-]|\s*&)", " ".join(line.split()).casefold()):
            continue
        block = lines[i: i + 1 + _LINES_AFTER_NAME]
        for site in sites:
            street = normalize_street(site.street)
            if not (site.postcode and any(c.isdigit() for c in street)):
                continue
            found = any(re.search(rf"(?<![a-z0-9]){re.escape(street)}(?![a-z0-9])", normalize_street(part)) for part in block)
            if found and any(re.search(rf"(?<!\d){re.escape(site.postcode)}(?!\d)", part) for part in block):
                return True
    return False


def confirmed_by_imprint(store: ResearchStore, company_id: int, name: str, sites: Sequence[LiveSite]) -> str | None:
    """The address of the legal notice that confirms the company, or None."""
    rows = store.query(
        "SELECT url, content_hash FROM documents WHERE company_id = ? AND kind = 'imprint' AND status = ? AND source = 'website' AND quality = 'official' ORDER BY id DESC",
        (company_id, OK))
    for row in rows:
        if any(names_at_address(page, name, sites) for page in store.text_pages(row["content_hash"]) or ()):
            return row["url"]
    return None
