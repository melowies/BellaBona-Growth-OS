"""Which pages of a company's website to read, and in which order. Rules and words come from config/research.yaml."""

from __future__ import annotations

import re
import zlib
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit, urlunsplit

from defusedxml.ElementTree import fromstring

from app.discovery.normalize import canonical_domain, registrable_domain, tokens
from app.research.config import Budget, ResearchConfig

HOME, JOB, OTHER = "home", "job", "other"
_TRACKING = re.compile(r"^(?:utm_[^=]*|gclid|fbclid)(?:=|$)", re.IGNORECASE)
_NOT_A_PAGE = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|ico|css|js|json|xml|rss|zip|gz|rar|exe|dmg|docx?|xlsx?|pptx?|csv|txt|mp[34]|mov|avi|webm|ics|vcf|eps|tiff?|dwg|step|woff2?)$", re.IGNORECASE)
_EXTENSION = re.compile(r"\.(?:html?|php\d?|aspx?|jsp|pdf)$", re.IGNORECASE)
_JOB_MARK = re.compile(r"\b(?:[mwfdx][ /|*,_-]){2}[mwfdxai]\b|\bmwd\b|\bgn\b(?=\W*$)|\ball genders\b", re.IGNORECASE)
_LEAD_IN = frozenset("unser unsere das die der ihr our the meet key alle all zum zur ueber zu wir als".split())
_PAGING = frozenset({"page", "seite"})
_LANGUAGE = re.compile(r"^(?:[a-z]{2})(?:[-_][a-zA-Z]{2})?$")
_LANGUAGES = frozenset("de en fr es it nl pl cs sk hu ro bg hr sl pt ru uk tr zh cn ja jp ko ar he da sv no fi et lv lt el us at ch".split())
MAX_NAME_WORDS = 4  # longer path segments and link texts are headlines, which mention topics without being about them


def canonical_url(url: str) -> str:
    """One spelling per address: lower-case host, no fragment, tracking or default port. The rest of the address stays."""
    parts = urlsplit(url.strip())
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != {"http": 80, "https": 443}.get(scheme):
        host = f"{host}:{parts.port}"
    query = "&".join(p for p in parts.query.split("&") if p and not _TRACKING.match(p))
    return urlunsplit((scheme, host, parts.path or "/", query, ""))


def page_key(url: str) -> str:
    """Equal for addresses that almost certainly are one page, so that only one of them is requested."""
    parts = urlsplit(canonical_url(url))
    return f"{parts.netloc.removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}"


def portal_tenant(url: str, portals: tuple[str, ...]) -> str | None:
    """The host of one employer at a job portal service, such as "muster.portal.example". The service itself has none."""
    host = canonical_domain(url) or ""
    name = next((host.removesuffix("." + p) for p in portals if host.endswith("." + p)), "")
    return host if name and name not in ("www", "api", "app", "cdn", "static", "support", "help") else None


# ----------------------------------------------------------------- one website
class SiteScope:
    """Which addresses belong to the company's website."""

    def __init__(self, website: str, shared_hosts: tuple[str, ...] = ()) -> None:
        self._shared = shared_hosts
        self._own = {self._identity(website)}

    def _identity(self, url: str) -> str:
        host = canonical_domain(url) or ""
        if any(host.endswith("." + shared) for shared in self._shared):
            return host  # every subdomain has another owner
        return registrable_domain(host) or ""

    def contains(self, url: str) -> bool:
        identity = self._identity(url)
        return bool(identity) and identity in self._own

    def same_site(self, a: str, b: str) -> bool:
        return self._identity(a) == self._identity(b)

    def is_website(self, url: str) -> bool:
        """Whether the address names a site at all. Some pages call "localhost" or a bare IP address their canonical home."""
        name = self._identity(url)
        return bool(name) and not name.rsplit(".", 1)[-1].isdigit()

    def accept_home(self, url: str) -> bool:
        """The company's own address leads to `url`. The same name under another ending is its website as well,
        another name is not: it is often the parent group."""
        own, other = ({i.split(".")[0].replace("-", "") for i in group} for group in (self._own, {self._identity(url)}))
        if not self.contains(url) and own & other - {""}:
            self._own.add(self._identity(url))
        return self.contains(url)


# -------------------------------------------------------------- classification
@dataclass(frozen=True)
class _Phrase:
    words: tuple[str, ...]
    prefix: bool   # the last word may go on
    leading: bool  # only at the start, after an article at most

    @classmethod
    def parse(cls, text: str) -> _Phrase:
        return cls(tuple(tokens(text)), text.endswith("*"), text.startswith("^"))

    def matches(self, found: list[str]) -> bool:
        size = len(self.words)
        for i in range(len(found) - size + 1):
            if self.leading and any(w not in _LEAD_IN for w in found[:i]):
                return False
            part = found[i:i + size]
            if part[:-1] == list(self.words[:-1]) and (part[-1].startswith(self.words[-1]) if self.prefix else part[-1] == self.words[-1]):
                return True
        return False


def _words(text: str) -> list[str]:
    """Words of a path segment or a link text, "UeberUns" as two. Numbers alone do not count."""
    return [w for w in tokens(re.sub(r"(?<=[a-zäöü])(?=[A-ZÄÖÜ])", " ", text)) if not w.isdigit()]


class PageClassifier:
    def __init__(self, config: ResearchConfig) -> None:
        self._kinds = [(kind, [_Phrase.parse(w) for w in words]) for kind, words in config.page_kinds.items()]
        self._job_parents = [_Phrase.parse(w) for w in config.job_parents]
        self._skip = [_Phrase.parse(w) for w in config.skip_words]
        self._press_topics = [_Phrase.parse(w) for w in config.press_topics]
        self._languages = config.languages

    def _segments(self, url: str) -> list[list[str]]:
        raw = [s for s in unquote(urlsplit(url).path).split("/") if s]
        if raw:
            raw[-1] = _EXTENSION.sub("", raw[-1])
        return [_words(s) for s in raw if s.lower() not in ("index", "home") and not (s.lower()[:2] in _LANGUAGES and _LANGUAGE.match(s))]

    def _named(self, words: list[str], *, any_length: bool = False) -> str | None:
        if not words or (len(words) > MAX_NAME_WORDS and not any_length):
            return None
        return next((kind for kind, phrases in self._kinds if any(p.matches(words) for p in phrases)), None)

    def kind(self, url: str, text: str = "") -> str:
        """The kind of a page from its address, else from its link text or title."""
        segments = self._segments(url)
        if _JOB_MARK.search(text) or (segments and _JOB_MARK.search(" ".join(segments[-1]))):
            return JOB
        for depth, words in enumerate(reversed(segments)):
            if kind := self._named(words, any_length=depth == 0 and is_pdf_url(url)):
                # Below a list of vacancies lies one vacancy, "koch-kantine" as well as "4711", but not "benefits".
                above = segments[:len(segments) - 1]
                last = [w for w in segments[-1] if w not in _LEAD_IN] if segments else []
                listed = any(p.matches(s) for p in self._job_parents for s in above if len(s) <= MAX_NAME_WORDS)
                if listed and not (depth == 0 and kind == "careers") and (depth > 0 or len(last) > 1) and not any(len(s) == 1 and s[0] in _PAGING for s in segments):
                    return JOB
                return kind
        return self._named(_words(text)) or OTHER

    def is_skipped(self, url: str, text: str = "") -> bool:
        if _NOT_A_PAGE.search(urlsplit(url).path):
            return True
        names = [*self._segments(url), _words(text)]
        return any(len(words) <= MAX_NAME_WORDS and any(p.matches(words) for p in self._skip) for words in names)

    def is_topical(self, url: str, text: str) -> bool:
        """Whether a headline speaks of sites, staff or growth."""
        words = [w for s in self._segments(url)[-1:] for w in s] + _words(text)
        return any(p.matches(words) for p in self._press_topics)

    def language_rank(self, url: str) -> int:
        """0 for the first language or none given, then the others in order. Unknown languages come last."""
        first = next((s for s in urlsplit(url).path.split("/") if s), "").lower()
        code = first[:2] if first[:2] in _LANGUAGES and _LANGUAGE.match(first) else (urlsplit(url).hostname or "").split(".")[0]
        if code not in _LANGUAGES:
            return 0
        code = {"at": "de", "ch": "de", "us": "en"}.get(code, code)
        return self._languages.index(code) if code in self._languages else len(self._languages)


def is_pdf_url(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


# --------------------------------------------------------------------- planning
@dataclass
class Candidate:
    url: str
    kind: str
    text: str = ""
    linked: bool = True  # found as a link, not only in a sitemap
    changed: str = ""    # date in a sitemap or an address: newer press first, never used as a publication date
    is_pdf: bool = False


@dataclass
class PagePlan:
    """Hands out one page after the other: every kind once before any kind twice, imprint, locations and careers first."""

    scope: SiteScope
    classifier: PageClassifier
    budget: Budget
    kinds: tuple[str, ...]                 # in order of use
    places: tuple[str, ...] = ()           # known towns and streets of the company
    _waiting: dict[str, Candidate] = field(default_factory=dict)
    _known: set[str] = field(default_factory=set)
    _taken: Counter = field(default_factory=Counter)
    pages_left: int = field(init=False)
    pdfs_left: int = field(init=False)

    def __post_init__(self) -> None:
        self.pages_left, self.pdfs_left = self.budget.pages, self.budget.pdfs
        self._place_words = [w for w in (tokens(p) for p in self.places) if w]

    def mark(self, url: str) -> bool:
        """Note that a page is read or being read. False if it was before."""
        key = page_key(url)
        new = key not in self._known
        self._known.add(key)
        self._waiting.pop(key, None)
        return new

    def add(self, url: str, text: str = "", *, linked: bool = True, changed: str = "") -> None:
        try:
            url, key = canonical_url(url), page_key(url)
        except ValueError:
            return
        if key in self._known or not self.scope.contains(url) or self.classifier.is_skipped(url, text):
            return
        known = self._waiting.get(key)
        kind = self.classifier.kind(url, text)
        if known is not None:
            known.linked, known.text, known.changed = known.linked or linked, known.text or text, known.changed or changed
            if known.kind == OTHER:
                known.kind = kind
            return
        candidate = Candidate(url, kind, text, linked, changed, is_pdf_url(url))
        if kind == OTHER and (candidate.is_pdf or not self._names_place(candidate)):
            return  # products, articles, data sheets: thousands of them, and nothing says they help
        self._waiting[key] = candidate

    def _names_place(self, candidate: Candidate) -> bool:
        words = tokens(f"{unquote(urlsplit(candidate.url).path)} {candidate.text}")
        return any(words[i:i + len(p)] == p for p in self._place_words for i in range(len(words) - len(p) + 1))

    def _rank(self, c: Candidate) -> tuple:
        depth = urlsplit(c.url).path.rstrip("/").count("/")
        press = c.kind == "press"
        language, taken = self.classifier.language_rank(c.url), self._taken[c.kind]
        if language and taken:
            taken += 2  # most likely the translation of a page that was read
        return (
            taken, self.kinds.index(c.kind) if c.kind in self.kinds else len(self.kinds), language,
            press and depth > 1 and self._taken["press"] == 0,  # the overview before its articles
            not self._names_place(c), press and not self.classifier.is_topical(c.url, c.text),
            tuple(-ord(ch) for ch in c.changed[:10]) if press else (), not c.linked, depth, len(c.url), c.url,
        )

    def next(self) -> Candidate | None:
        """The best page that is still within the budget, or None."""
        fitting = [
            c for c in self._waiting.values()
            if (self.pdfs_left if c.is_pdf else self.pages_left) > 0 and self._taken[c.kind] < self.budget.per_kind.get(c.kind, self.budget.pages)
        ]
        if not fitting:
            return None
        best = min(fitting, key=self._rank)
        self.mark(best.url)
        self._taken[best.kind] += 1
        self.spend(best.is_pdf)
        return best

    def spend(self, is_pdf: bool = False) -> None:
        if is_pdf:
            self.pdfs_left -= 1
        else:
            self.pages_left -= 1


# --------------------------------------------------------------------- sitemaps
_GOOD_SITEMAP = re.compile(r"page|seite|job|karriere|career|standort|location|news|press|post", re.IGNORECASE)
_POOR_SITEMAP = re.compile(r"produ[ck]t|shop|categor|kategori|tag|author|image|video|attachment|artikel", re.IGNORECASE)


def sitemap_rank(url: str) -> tuple[int, str]:
    name = urlsplit(url).path
    return (2 if _POOR_SITEMAP.search(name) else 0 if _GOOD_SITEMAP.search(name) else 1), url


def parse_sitemap(content: bytes, max_urls: int, max_bytes: int) -> tuple[list[tuple[str, str]], list[str]]:
    """(addresses with their change date, further sitemaps). Raises ValueError for anything that is not a sitemap."""
    if content[:2] == b"\x1f\x8b":
        unpack = zlib.decompressobj(wbits=31)
        try:
            content = unpack.decompress(content, max_bytes)
        except zlib.error as exc:
            raise ValueError("damaged archive") from exc
        if unpack.unconsumed_tail:
            raise ValueError("too large")
    try:
        root = fromstring(content, forbid_dtd=True)
    except Exception as exc:  # broken XML and the attacks defusedxml refuses
        raise ValueError(f"no readable sitemap ({type(exc).__name__})") from exc
    pages: list[tuple[str, str]] = []
    maps: list[str] = []
    for entry in root:
        values = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in entry}
        if not (address := values.get("loc")):
            continue
        if entry.tag.endswith("sitemap"):
            maps.append(address)
        elif len(pages) < max_urls:
            pages.append((address, values.get("lastmod", "")[:10]))
    return pages, sorted(maps[:1000], key=sitemap_rank)
