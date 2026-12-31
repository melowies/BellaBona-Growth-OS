"""Is a headcount on a website the company's own, and is it today's? Asked with the checks of app/research.

app/research builds on app/discovery, so app/discovery/website.py imports this module only when it runs a check.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import datetime

from app.research.attribution import is_own_name, site_label
from app.research.claims import CompanyContext, Site
from app.research.documents import SourceDocument
from app.research.extract import prove_own_site
from app.research.headcount import borrowed_or_old
from app.research.text import clean

# (start of the number, end of the number, end of the statement) in the page text -> why it is not used, or None.
Judge = Callable[[int, int, int], str | None]


def page_judges(
    name: str, website: str, legal_name: str | None, towns: Iterable[str], pages: Sequence[tuple[str, str, str]], read_at: datetime,
) -> dict[str, Judge]:
    """One judge per page. `pages` are (address, text, kind) with the kinds home, imprint and about.

    `legal_name` is the one the imprint of this website states. The research name check must identify it as the same
    company: "Muster Technik Holding AG" for "Muster Technik" is the parent and proves nothing."""
    if any(site_label(url) != site_label(website) for url, _, _ in pages):
        website = ""  # the company's address leads to another one, perhaps its parent's: neither proves anything
    own = bool(legal_name) and is_own_name(legal_name, CompanyContext(name, website))
    company = CompanyContext(name, website, legal_name if own else None, tuple(Site(town) for town in towns if town))
    documents = [SourceDocument(url, text, read_at, kind) for url, text, kind in pages]
    documents = [replace(d, own_site=True) for d in documents] if own else prove_own_site(company, documents)
    return {document.url: _judge(document, text, company) for document, (_, text, _) in zip(documents, pages, strict=True)}


def _judge(document: SourceDocument, text: str, company: CompanyContext) -> Judge:
    def judge(start: int, num_end: int, end: int) -> str | None:
        # The checks read a cleaned text, in which soft hyphens and double spaces are gone.
        at = len(clean(text[:start] + "0")) - 1
        return borrowed_or_old(document, at, len(clean(text[:num_end])), len(clean(text[:end])), company)

    return judge
