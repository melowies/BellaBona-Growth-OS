"""The company's own website: home page, sitemaps and the pages and PDFs most likely to hold the facts we need."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit

from app.db.base import utc_now
from app.discovery.config import HttpConfig
from app.discovery.http import FetchError, PoliteHttp
from app.discovery.netguard import AddressGuard
from app.discovery.responses import FetchResult
from app.research.cache import ResearchCache
from app.research.claims import CompanyContext
from app.research.config import Budget, ResearchConfig
from app.research.documents import CachedPage, LiveCache
from app.research.markup import date_in_path, read_page, redact
from app.research.pages import HOME, OTHER, Candidate, PageClassifier, PagePlan, SiteScope, canonical_url, page_key, parse_sitemap, portal_tenant
from app.research.pdf import is_pdf, read_pdf
from app.research.reservations import FILE_REASON, Reservations, Reserved, reserved_by_header
from app.research.sources.base import BLOCKED, NO_TEXT, OK, RESERVED, WRONG_TYPE, CollectedDocument, SourceInfo
from app.research.sources.reading import READING_ERRORS, OtherSite, failure, is_binary, is_readable
from app.research.store import ResearchStore
from app.research.text import clean

KEY = "website"
# Lists of further pages, read one level deeper.
_OVERVIEWS = frozenset({HOME, "locations", "careers", "press"})


def research_http(config: HttpConfig, store: ResearchStore, *, guard: AddressGuard | None = None, **options) -> PoliteHttp:
    """The shared client with the research database as cache, so that nothing is written to the live one."""
    return PoliteHttp(config, cache=ResearchCache(store), guard=guard, **options)


class WebsiteSource:
    def __init__(self, http: PoliteHttp, store: ResearchStore, config: ResearchConfig, *, live: LiveCache | None = None) -> None:
        """`live` is the application's page cache, read-only. Its pages replace a request while they are recent."""
        self.info = SourceInfo.from_settings(KEY, config.sources[KEY])
        self._http, self._store, self._config, self._live = http, store, config, live
        self._classifier = PageClassifier(config)
        self._reservations = Reservations(http, KEY)

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        """Every page, whether read, unchanged or unreadable. Save each one before asking for the next."""
        yield from self._pages(company_id, company, budget)
        # A reservation declared since then also covers stored pages that were not visited this time.
        for url, final_url, kind in self._store.readable_pages(company_id, KEY):
            if self._reservations.already_known(final_url or url):
                yield self._document(url, kind, RESERVED, FILE_REASON)

    def _pages(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        scope = SiteScope(company.website, self._config.shared_hosts)
        places = tuple(p for site in company.sites for p in (site.town, site.street) if p)
        plan = PagePlan(scope, self._classifier, budget, tuple(self._config.page_kinds), places)
        try:
            home_url = canonical_url(company.website)
        except ValueError:
            yield self._document(company.website, HOME, BLOCKED, "invalid address")
            return
        plan.mark(home_url)
        plan.spend()
        home = self._read(company_id, Candidate(home_url, HOME), scope, raw_url=company.website)
        yield home
        if home.status not in (OK, NO_TEXT):
            return
        start = home.final_url or home_url
        plan.mark(start)
        self._add_links(plan, home)
        self._add_sitemaps(plan, start, scope, budget)
        while (candidate := plan.next()) is not None:
            document = self._read(company_id, candidate, scope)
            moved = document.final_url is not None and page_key(document.final_url) != page_key(candidate.url)
            if moved and not plan.mark(document.final_url):
                continue  # leads to a page that was read already
            if document.kind in _OVERVIEWS:
                self._add_links(plan, document)
            yield document

    # ----------------------------------------------------------------- planning
    @staticmethod
    def _add_links(plan: PagePlan, document: CollectedDocument) -> None:
        for url, text in document.links:
            plan.add(url, text)

    def _add_sitemaps(self, plan: PagePlan, home_url: str, scope: SiteScope, budget: Budget) -> None:
        waiting = self._http.sitemaps(home_url, provider=KEY) or [urljoin(home_url, "/sitemap.xml")]
        seen: set[str] = set()
        files, urls = budget.sitemap_files, budget.sitemap_urls
        while waiting and files > 0 and urls > 0:
            address = waiting.pop(0)
            if address in seen or not scope.contains(address):
                continue
            seen.add(address)
            files -= 1
            try:
                answer = self._fetch(address, scope, self._config.limits.html_bytes, retries=0)
                if reserved_by_header(answer.headers):
                    continue
                pages, further = parse_sitemap(answer.content, urls, self._config.limits.html_bytes)
            except (FetchError, ValueError):
                continue  # optional: the links of the home page remain
            urls -= len(pages)
            waiting += further
            for url, changed in pages:
                plan.add(url, linked=False, changed=changed)

    # ------------------------------------------------------------------ reading
    def _check(self, scope: SiteScope, is_home: bool) -> Callable[[str], None]:
        belongs = scope.accept_home if is_home else scope.contains

        def check(url: str) -> None:
            if not belongs(url):
                raise OtherSite("leads to another website", url=url)
            self._http.require_robots(url, provider=KEY)  # before the reservations: they are a request of their own
            self._reservations.check(url)

        return check

    def _fetch(
        self, url: str, scope: SiteScope, max_bytes: int, *, is_home: bool = False, headers: dict[str, str] | None = None,
        retries: int = 1,
    ) -> FetchResult:
        return self._http.get_if_allowed(
            url, provider=KEY, check=self._check(scope, is_home), max_bytes=max_bytes,
            timeout=self._config.limits.timeout_seconds, max_seconds=self._config.limits.request_seconds, max_retries=retries, headers=headers,
        )

    def _recent(self, moment: datetime) -> bool:
        return utc_now() - moment < timedelta(days=self._config.reuse_days)

    def _read(self, company_id: int, page: Candidate, scope: SiteScope, *, raw_url: str | None = None) -> CollectedDocument:
        try:
            return self._read_or_raise(company_id, page, scope, raw_url or page.url)
        except READING_ERRORS as exc:
            status, reason, temporary = failure(exc)
            return self._document(page.url, page.kind, status, reason, temporary=temporary)

    def _read_or_raise(self, company_id: int, page: Candidate, scope: SiteScope, raw_url: str) -> CollectedDocument:
        is_home = page.kind == HOME
        headers: dict[str, str] = {}
        unchanged: CollectedDocument | None = None
        state = self._store.page_state(company_id, page.url)
        if state is not None:
            unchanged = self._document(
                page.url, state.kind, OK, None, final_url=state.final_url, links=state.links, retrieved_at=state.fetched_at, unchanged=True)
            if self._recent(state.fetched_at):
                address = state.final_url or page.url
                if is_home and not scope.same_site(address, page.url):
                    scope.accept_home(address)  # its own rules are checked with each of its pages
                    address = page.url
                self._refuse_if_forbidden(address, scope, is_home)
                return unchanged
            if state.etag:
                headers["If-None-Match"] = state.etag
            if state.last_modified:
                headers["If-Modified-Since"] = state.last_modified
        elif (cached := self._from_live_cache(raw_url, page.url)) is not None:
            self._refuse_if_forbidden(page.url, scope, is_home)
            return self._web_page(page, scope, cached.body, page.url, cached.content_type, cached.fetched_at)

        limits = self._config.limits
        max_bytes = limits.pdf_bytes if page.is_pdf else limits.html_bytes
        answer = self._fetch(page.url, scope, max_bytes, is_home=is_home, headers=headers)
        if answer.not_modified and not reserved_by_header(answer.headers):
            # Only valid while the text is still there: it may have been deleted since the request was prepared.
            if unchanged is not None and self._store.page_state(company_id, page.url) is not None:
                if is_home and unchanged.final_url:
                    scope.accept_home(unchanged.final_url)  # as when the page was read
                return replace(unchanged, retrieved_at=utc_now())
            answer = self._fetch(page.url, scope, max_bytes, is_home=is_home)
            if answer.not_modified:
                raise FetchError("'not modified' without having sent the page", url=page.url, status_code=304)
        return self._from_answer(page, scope, answer)

    def _refuse_if_forbidden(self, url: str, scope: SiteScope, is_home: bool) -> None:
        """The rules of the site may have changed since a stored page was read."""
        self._check(scope, is_home)(url)

    def _from_live_cache(self, *urls: str) -> CachedPage | None:
        if self._live is None:
            return None
        pages = (self._live.get(url) for url in dict.fromkeys(urls))
        return next((p for p in pages if p is not None and p.body and self._recent(p.fetched_at)), None)

    def _from_answer(self, page: Candidate, scope: SiteScope, answer: FetchResult) -> CollectedDocument:
        final = canonical_url(answer.url)
        if reserved_by_header(answer.headers):
            raise Reserved("text and data mining reserved (header)", url=final)
        declared = (answer.content_type or "").split(";")[0].strip().lower()
        if is_pdf(answer.content):
            document = self._pdf(page, answer.content, final, declared)
        elif page.is_pdf or (declared and "html" not in declared) or is_binary(answer.content):
            document = self._document(
                page.url, page.kind, WRONG_TYPE, f"not the expected type ({declared or 'unknown'})", final_url=final, content_type=declared)
        else:
            document = self._web_page(page, scope, answer.text, final, declared or None, utc_now())
        return replace(document, etag=answer.headers.get("etag"), last_modified=answer.headers.get("last-modified"))

    def _pdf(self, page: Candidate, content: bytes, final: str, content_type: str) -> CollectedDocument:
        result = read_pdf(content, self._config.limits)
        title = redact(clean(result.title)) or page.text
        kind = page.kind if page.kind != OTHER else self._classifier.kind(page.url, title)
        published, method = date_in_path(final), "path"
        if published is None and kind == "report":
            published, method = result.created_on, "pdf"
        return self._document(
            page.url, kind, result.status, result.reason, final_url=final, content_type=content_type, title=title,
            pages=tuple(clean(redact(clean(text))) for text in result.pages), paged=True, truncated=result.truncated,
            published_on=published, published_method=method if published else None,
        )

    def _web_page(
        self, page: Candidate, scope: SiteScope, body: str, final: str, content_type: str | None, retrieved_at: datetime,
    ) -> CollectedDocument:
        content = read_page(body, final)
        if content.reserved:
            raise Reserved("text and data mining reserved (meta tag)", url=final)
        # The live cache does not keep redirect targets, so the page's own canonical address is checked as well.
        belongs = scope.accept_home if page.kind == HOME else scope.contains
        if content.canonical and scope.is_website(content.canonical) and not belongs(content.canonical):
            raise OtherSite("belongs to another website", url=content.canonical)
        if page.kind == HOME and content.canonical and scope.is_website(content.canonical) and not scope.same_site(content.canonical, final):
            # The company's second domain. Kept as the final address, or the next run would take its pages for a foreign site.
            final = canonical_url(content.canonical)
        kind = page.kind if page.kind != OTHER else self._classifier.kind(page.url, content.title)
        links = tuple(link for link in content.links if self._is_useful(*link, scope)) if kind in _OVERVIEWS else ()
        readable = is_readable(content)
        return self._document(
            page.url, kind, OK if readable else NO_TEXT, None if readable else "no readable text, probably built with JavaScript",
            final_url=final, content_type=content_type, retrieved_at=retrieved_at, title=content.title, description=content.description,
            pages=(content.text,) if readable else (), links=links, published_on=content.published_on,
            published_method=content.published_method, structured_data=content.structured_data,
        )

    def _is_useful(self, url: str, text: str, scope: SiteScope) -> bool:
        try:
            if portal_tenant(url, self._config.job_portals):  # the company's vacancies at a hosting service, read later
                return True
            return scope.contains(url) and not self._classifier.is_skipped(url, text)
        except ValueError:
            return False

    def _document(self, url: str, kind: str, status: str, reason: str | None, **details) -> CollectedDocument:
        return CollectedDocument(**{
            "url": url, "source": KEY, "kind": kind, "status": status, "status_reason": reason, "retrieved_at": utc_now(),
            "official": self.info.official, "quality": self.info.quality, **details,
        })

