"""The company's vacancies at a job portal service, reached from a link on its own website: "muster.portal.example".

The link proves whose portal it is. Groups share one portal, so each page must also name the company before any other
organisation, or link back to its website and name no other organisation.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urlsplit

from app.discovery.http import PoliteHttp
from app.discovery.normalize import canonical_domain
from app.research.attribution import _mentions, is_own_name, organisations
from app.research.claims import CompanyContext
from app.research.config import Budget, ResearchConfig
from app.research.markup import PageContent
from app.research.matching import Verdict, site_identity
from app.research.pages import JOB, PageClassifier, page_key, portal_tenant
from app.research.sources.base import CollectedDocument, SourceInfo
from app.research.sources.thirdparty import Allowance, ThirdPartyReader
from app.research.sources.website import KEY as WEBSITE
from app.research.store import ResearchStore

KEY = "job_portal"
_ONE_JOB = re.compile(r"/(?:jobs?|o|vacanc(?:y|ies)|stellen\w*|positions?|offer)/(?:[^/]+/)*[^/]*[\w\d]", re.IGNORECASE)
_INSIDE_A_NAME = re.compile(r"(?<=\w):(?=\w)")
_NOT_A_JOB = re.compile(r"/(?:apply|bewerb\w*|login|register|privacy|datenschutz|impressum|about|subscribe)\b|/new(?:/|$)", re.IGNORECASE)


class JobPortalSource:
    def __init__(self, http: PoliteHttp, store: ResearchStore, config: ResearchConfig, allowance: Allowance) -> None:
        self.info = SourceInfo.from_settings(KEY, config.sources[KEY])
        self._store, self._config, self._allowance = store, config, allowance
        self._reader = ThirdPartyReader(http, store, config, KEY)
        self._classifier = PageClassifier(config)

    def documents(self, company_id: int, company: CompanyContext, budget: Budget) -> Iterator[CollectedDocument]:
        def judge(content: PageContent) -> Verdict:
            text = _INSIDE_A_NAME.sub("", content.text)  # "CodeCamp:N GmbH" is one name
            named = [name for _, _, name in organisations(text)]
            others = [name for name in named if not is_own_name(name, company)]
            if named and named[0] in others:  # "Muster Logistik GmbH, a company of Muster GmbH"
                return Verdict(False, f"the portal is linked from the company's website, but this page names {named[0]}")
            if _mentions(f"{content.title}\n{content.text}", company):
                return Verdict(True, "a link on the company's website, and its name on the page")
            own = site_identity(company.website, self._config.shared_hosts)
            if own and any(site_identity(url, self._config.shared_hosts) == own for url, _ in content.links):
                if not others:
                    return Verdict(True, f"links to {own} in both directions")
                return Verdict(False, f"the portal is linked from the company's website, but this page names {others[0]}")
            return Verdict(False, "the portal is linked from the company's website, but this page does not name the company")

        linked = [url for url, _ in self._store.page_links(company_id, WEBSITE) if portal_tenant(url, self._config.job_portals)]
        if not linked:
            return
        host = portal_tenant(linked[0], self._config.job_portals)  # one portal per company
        waiting = sorted((u for u in linked if canonical_domain(u) == host), key=lambda u: (self._is_job(u, ""), len(u)))
        seen: set[str] = set()
        left = budget.portal_pages
        while waiting and left > 0:
            url = waiting.pop(0)
            if page_key(url) in seen:
                continue
            seen.add(page_key(url))
            if not self._allowance.take_page():
                return
            left -= 1
            document = self._reader.document(company_id, url, JOB if self._is_job(url, "") else "careers", self.info, judge)
            yield document
            if document.kind == "careers":
                waiting = [u for u, text in document.links if canonical_domain(u) == host and self._is_job(u, text)] + waiting

    def _is_job(self, url: str, text: str) -> bool:
        path = urlsplit(url).path
        return not _NOT_A_JOB.search(path) and (bool(_ONE_JOB.search(path)) or self._classifier.kind(url, text) == JOB)
