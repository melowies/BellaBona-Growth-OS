"""Pages outside the company's own website: found by a search or a link, read politely, kept only if they are certainly
about this company. A search result itself is never evidence; its text is not even stored."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from app.db.base import utc_now
from app.discovery.http import FetchError, PoliteHttp
from app.discovery.normalize import canonical_domain, registrable_domain
from app.discovery.responses import FetchResult
from app.research.claims import CompanyContext
from app.research.config import ResearchConfig
from app.research.markup import PageContent, read_page
from app.research.matching import Verdict
from app.research.pages import canonical_url
from app.research.reservations import Reservations, Reserved, reserved_by_header
from app.research.sources.base import NO_MATCH, NO_TEXT, OK, WRONG_TYPE, CollectedDocument, SourceInfo
from app.research.sources.reading import READING_ERRORS, OtherSite, failure, is_binary, is_readable
from app.research.store import ResearchStore


@dataclass
class Allowance:
    """What may still be asked and read for one company, over all sources together."""

    queries: int
    pages: int

    def take_query(self) -> bool:
        self.queries -= 1
        return self.queries >= 0

    def take_page(self) -> bool:
        self.pages -= 1
        return self.pages >= 0


Judge = Callable[[PageContent], Verdict]


class ThirdPartyReader:
    def __init__(self, http: PoliteHttp, store: ResearchStore, config: ResearchConfig, provider: str) -> None:
        self._http, self._store, self._config, self._provider = http, store, config, provider
        self._reservations = Reservations(http, provider, read_robots=True)

    @property
    def not_before(self) -> datetime:
        """Answers and pages from before this moment are asked for again."""
        return utc_now() - timedelta(days=self._config.reuse_days)

    def check(self, url: str) -> None:
        """Raises FetchError if the rules of the site forbid this address."""
        self._http.require_robots(url, provider=self._provider)
        self._reservations.check(url)

    def fetch(self, url: str, *, params: dict[str, str] | None = None, retries: int = 1, **options) -> FetchResult:
        """One address, with the rules of its site applied to every redirect. It may not lead to another site."""
        owner = registrable_domain(canonical_domain(url))

        def check(address: str) -> None:
            if registrable_domain(canonical_domain(address)) != owner:
                raise OtherSite("leads to another website", url=address)
            self.check(address)

        limits = self._config.limits
        answer = self._http.get_if_allowed(
            url, provider=self._provider, check=check, max_bytes=limits.html_bytes, timeout=limits.timeout_seconds,
            max_seconds=limits.request_seconds, max_retries=retries, params=params, cache=False, **options)
        if reserved_by_header(answer.headers):
            raise Reserved("text and data mining reserved (header)", url=url)
        return answer

    def page(self, url: str) -> tuple[PageContent, FetchResult]:
        """A readable web page. Raises FetchError otherwise."""
        answer = self.fetch(url)
        declared = (answer.content_type or "").split(";")[0].strip().lower()
        if (declared and "html" not in declared) or is_binary(answer.content):
            raise FetchError(f"not a web page ({declared or 'unknown'})", url=url, status_code=answer.status_code)
        content = read_page(answer.text, answer.url)
        if content.reserved:
            raise Reserved("text and data mining reserved (meta tag)", url=url)
        return content, answer

    def document(self, company_id: int, url: str, kind: str, info: SourceInfo, judge: Judge) -> CollectedDocument:
        """The page as a document if `judge` accepts it, otherwise only its address with the reason."""
        url = canonical_url(url)

        def result(status: str, reason: str | None = None, **details) -> CollectedDocument:
            return CollectedDocument(**{
                "url": url, "source": info.key, "kind": kind, "status": status, "status_reason": reason, "retrieved_at": utc_now(),
                "official": info.official, "quality": info.quality, "publisher": urlsplit(url).hostname, **details})

        try:
            state = self._store.page_state(company_id, url)
            if state is not None and state.fetched_at >= self.not_before:
                self.check(url)  # the rules may have changed since
                return result(OK, retrieved_at=state.fetched_at, links=state.links, unchanged=True)
            known = self._store.latest(company_id, url)
            if known is not None and known["status"] in (NO_MATCH, NO_TEXT, WRONG_TYPE) and datetime.fromisoformat(known["retrieved_at"]) >= self.not_before:
                return result(known["status"], known["status_reason"])
            content, answer = self.page(url)
        except READING_ERRORS as exc:
            status, reason, temporary = failure(exc)
            return result(status, reason, temporary=temporary)
        if not is_readable(content):
            return result(NO_TEXT, "no readable text, probably built with JavaScript")
        verdict = judge(content)
        if not verdict.matched:
            return result(NO_MATCH, verdict.reason)
        dated = kind != "encyclopedia"  # there the date is the day the article was started, not the age of its facts
        return result(
            OK, final_url=canonical_url(answer.url), content_type=answer.content_type, title=content.title,
            description=f"Matched by {verdict.reason}", pages=(content.text,), links=content.links, published_on=content.published_on if dated else None,
            published_method=content.published_method if dated else None, structured_data=content.structured_data,
            etag=answer.headers.get("etag"), last_modified=answer.headers.get("last-modified"))
