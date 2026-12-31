"""Search in open indexes: Wikipedia, and the search of websites built with WordPress, such as a city's business blog.

No general web search is free, needs no key and permits this use, see docs/phase4/sources.md. Every hit is a page to
read, never evidence. What was asked is kept, so a resumed or repeated run sends the same question only after its time.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import quote, urljoin

from app.discovery.http import FetchError, PoliteHttp
from app.research.claims import CompanyContext
from app.research.config import Budget, ResearchConfig, SourceSettings
from app.research.markup import PageContent
from app.research.matching import judge_article, judge_profile, name_key, names_of, same_name
from app.research.pages import page_key
from app.research.sources.base import CollectedDocument, SourceInfo
from app.research.sources.gleif import search_term
from app.research.sources.thirdparty import Allowance, ThirdPartyReader
from app.research.store import ResearchStore

WIKIPEDIA, WORDPRESS = "wikipedia", "wordpress"
HITS = 10  # per question
_BRACKETS = re.compile(r"\s*\([^)]*\)\s*$")


@dataclass(frozen=True)
class Hit:
    url: str
    title: str


def read_hits(adapter: str, address: str, text: str) -> list[Hit]:
    """The hits of an answer. Raises ValueError for anything else than a list of them."""
    data = json.loads(text)
    try:
        if adapter == WIKIPEDIA:
            return [Hit(urljoin(address, "/wiki/" + quote(p["key"], safe="/:_-(),.")), str(p["title"])) for p in data["pages"]]
        return [Hit(str(p["url"]), html.unescape(str(p["title"]))) for p in data if str(p["url"]).startswith("http")]
    except (KeyError, TypeError) as exc:
        raise ValueError("unexpected answer") from exc


class SearchSource:
    def __init__(
        self, key: str, settings: SourceSettings, http: PoliteHttp, store: ResearchStore, config: ResearchConfig, allowance: Allowance,
    ) -> None:
        self.info = SourceInfo.from_settings(key, settings)
        self._settings, self._store, self._config, self._allowance = settings, store, config, allowance
        self._reader = ThirdPartyReader(http, store, config, key)

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        """Raises FetchError if the search cannot be asked: then nothing is known, which is not the same as no hit."""
        def judge(content: PageContent, title: str):
            links = [url for url, _ in content.links]
            if self._settings.kind in ("encyclopedia", "profile"):
                return judge_profile(company, title, content.text, links, self._config.shared_hosts)
            return judge_article(company, content.text, links, self._config.shared_hosts)

        own_names = names_of(company.name, company.legal_name)
        seen: set[str] = set()
        left = budget.pages_per_search
        for term in list(dict.fromkeys(filter(None, map(search_term, (company.name, company.legal_name or "")))))[:budget.queries_per_search]:
            for hit in self._ask(company_id, term):
                title = _BRACKETS.sub("", hit.title)
                if self._settings.adapter == WIKIPEDIA and not same_name(own_names, title):
                    continue  # an encyclopedia has one article per company; the others only mention it
                if left <= 0 or page_key(hit.url) in seen:
                    continue
                seen.add(page_key(hit.url))
                if not self._allowance.take_page():
                    return
                left -= 1
                yield self._reader.document(company_id, hit.url, self._settings.kind, self.info, lambda content, title=title: judge(content, title))

    def _ask(self, company_id: int, term: str) -> list[Hit]:
        if len(name_key(term)) < 3:
            return []  # finds everything and proves nothing
        known = self._store.answer(company_id, self.info.key, term, self._reader.not_before)
        if known is None:
            if not self._allowance.take_query():
                return []
            settings = self._settings
            params = {"q": f'"{term}"', "limit": str(HITS)} if settings.adapter == WIKIPEDIA else {"search": term, "per_page": str(HITS)}  # some sites find nothing for a term in quotation marks
            answer = self._reader.fetch(
                settings.search_url, params=params, min_interval=settings.min_interval_seconds, headers={"Accept": "application/json"})
            try:
                hits = read_hits(settings.adapter, settings.address, answer.text)
            except (ValueError, RecursionError) as exc:
                raise FetchError("unexpected answer", url=settings.search_url) from exc
            known = [[hit.url, hit.title[:200]] for hit in hits[:HITS]]
            self._store.remember_answer(company_id, self.info.key, term, known)
        return [Hit(url, title) for url, title in known]
