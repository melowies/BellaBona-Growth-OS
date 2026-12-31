"""Websites for companies without a known one. A candidate comes from a company of the same name, from a link in the
encyclopedia article about it, or is the company's name as an address. It becomes a proposal only if its own imprint names the company with its legal form and address.

A proposal never changes the live record. A person decides.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from app.db.base import utc_now
from app.discovery.http import FetchError, PoliteHttp
from app.discovery.netguard import resolve
from app.discovery.normalize import canonical_domain, registrable_domain, tokens
from app.research.claims import CompanyContext
from app.research.config import Budget, ResearchConfig
from app.research.matching import Verdict, form_of, judge_imprint, name_key, site_identity
from app.research.pages import HOME, PageClassifier, SiteScope, canonical_url
from app.research.sources.base import OK, UNREACHABLE, CollectedDocument, SourceInfo
from app.research.sources.gleif import search_term
from app.research.sources.reading import READING_ERRORS, OtherSite, failure
from app.research.sources.search import WIKIPEDIA
from app.research.sources.thirdparty import ThirdPartyReader
from app.research.store import ResearchStore

KEY = "proposed_website"
MIN_NAME = 5  # shorter names belong to somebody else almost always


@dataclass(frozen=True)
class Candidate:
    url: str
    method: str


def exists(url: str) -> bool:
    """Whether the name of the website is known at all. Asked twice, because a slow name server fails the first time and
    then remembers the answer, while a request to the website would give up."""
    for _ in range(2):
        try:
            return bool(resolve(urlsplit(url).hostname or "", 443))
        except OSError:
            continue
    return False


def derived_addresses(company: CompanyContext) -> list[str]:
    """The name as an address: "Hans Muster Bau GmbH" gives hans-muster-bau.de, hansmusterbau.de and hansmusterbau.com."""
    found: list[str] = []
    for name in (company.legal_name, company.name):
        words = tokens(search_term(name)) if name else []
        if len(name_key(name)) >= MIN_NAME:
            found += [f"https://www.{label}" for label in ("-".join(words) + ".de", "".join(words) + ".de", "".join(words) + ".com") if len(label) <= 63]
    return [f"{url}/" for url in dict.fromkeys(found)]


class DomainFinder:
    """A source of documents: the home page and imprint of a proven candidate, which is not yet confirmed by a person."""

    def __init__(self, http: PoliteHttp, store: ResearchStore, config: ResearchConfig, twins: Sequence[Candidate] = ()) -> None:
        self.info = SourceInfo.from_settings(KEY, config.sources[KEY])
        self._store, self._config, self._twins = store, config, tuple(twins)
        self._reader = ThirdPartyReader(http, store, config, KEY)
        self._classifier = PageClassifier(config)

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        if company.website or not any(s.postcode or s.town for s in company.sites):
            return  # without an address nothing could be proven
        if not form_of(company.legal_name) and not form_of(company.name) and len(tokens(company.name)) < 2:
            derived: list[Candidate] = []  # "Bauhof", "Magazin": a word, not a name
        else:
            derived = [Candidate(url, "name_as_address") for url in derived_addresses(company)]
        for candidate in (*self._twins, *self._linked(company_id, company), *derived)[:budget.domain_candidates]:
            answer = self._store.answer(company_id, KEY, candidate.url, self._reader.not_before)
            if answer is None:
                if not exists(candidate.url):
                    continue  # not kept: it may also have been the name server
                answer = self._prove(company, candidate.url)
                if answer.pop("temporary", False):  # nothing was learned, so it is asked again next time
                    yield CollectedDocument(
                        url=candidate.url, source=KEY, kind=HOME, status=UNREACHABLE, status_reason=str(answer["reason"]),
                        retrieved_at=utc_now(), official=False, quality=self.info.quality, temporary=True)
                    continue
                self._store.remember_answer(company_id, KEY, candidate.url, answer)
            if not answer["proven"]:
                continue
            self._store.propose_website(company_id, answer["home"], candidate.method, f"{answer['reason']} ({answer['imprint']})")
            for url, kind in ((answer["imprint"], "imprint"), (answer["home"], HOME)):
                document = self._reader.document(company_id, url, kind, self.info, lambda _: Verdict(True, answer["reason"]))
                # Nobody confirmed the website yet, so the page is not the company's own statement.
                yield replace(document, description=f"Proposed website: {answer['reason']}") if document.status == OK and not document.unchanged else document
            return

    def _linked(self, company_id: int, company: CompanyContext) -> list[Candidate]:
        """Websites linked from the encyclopedia article about the company, if their address contains a word of its name."""
        words = [w for w in tokens(search_term(company.name)) if len(w) >= MIN_NAME]
        domains = dict.fromkeys(registrable_domain(canonical_domain(url)) for url, _ in self._store.page_links(company_id, WIKIPEDIA))
        return [Candidate(f"https://www.{d}/", "linked_in_encyclopedia") for d in domains if d and any(w in d.split(".")[0] for w in words)][:2]

    def _prove(self, company: CompanyContext, url: str) -> dict[str, object]:
        """Reads the home page and its imprint. The answer is kept, whatever it is."""
        def no(reason: str, temporary: bool = False) -> dict[str, object]:
            return {"proven": False, "reason": reason, "temporary": temporary}

        try:
            try:
                home, answer = self._reader.page(url)
            except OtherSite as exc:  # muster-bau.de may lead to musterbau.de; the imprint there decides
                home, answer = self._reader.page(exc.url)
            scope = SiteScope(answer.url, self._config.shared_hosts)
            if site_identity(answer.url, self._config.shared_hosts) is None:
                return no("a platform, not a website of its own")
            imprints = [u for u, text in home.links if scope.contains(u) and self._classifier.kind(u, text) == "imprint"]
            if not imprints:
                return no("no imprint found")
            address = canonical_url(min(imprints, key=len))
            verdict = judge_imprint(company, self._reader.page(address)[0].text)
        except FetchError as exc:
            return no(failure(exc)[1], temporary=failure(exc)[2])
        except READING_ERRORS as exc:
            return no(f"page could not be processed ({type(exc).__name__})")
        if not verdict.matched:
            return no(verdict.reason)
        return {"proven": True, "reason": verdict.reason, "home": canonical_url(answer.url), "imprint": address}
