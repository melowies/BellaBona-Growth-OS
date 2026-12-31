"""Is an external record, article or known website about exactly this company? In doubt the answer is no.

A name alone never proves it, and neither does a web address, because groups share one. A record belongs to the company
only if the legal name agrees and an address or the company's own domain confirms it. Two candidates mean no match.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from app.discovery.normalize import (
    canonical_domain, fold_german, legal_form, normalize_city, normalize_name, normalize_postcode, normalize_street, registrable_domain,
)
from app.research.attribution import _CLIENT_CUE, _COMMON_NOUN, _GROUP_WORDS, _SENTENCE_WORD, JOB_AD, _words, organisations
from app.research.claims import CompanyContext, Site

T = TypeVar("T")
# Registers write the legal form in full.
_LONG_FORMS = (
    (re.compile(r"\bgesellschaft (?:mit beschraenkter haftung|m\.? ?b\.? ?h\b\.?)"), "gmbh"),
    (re.compile(r"\bg\.? ?m\.? ?b\.? ?h\b\.?"), "gmbh"),
    (re.compile(r"\bmit beschraenkter haftung"), "mbh"),
    (re.compile(r"\bkommanditgesellschaft auf aktien\b"), "kgaa"),
    (re.compile(r"\bkommanditgesellschaft\b"), "kg"),
    (re.compile(r"\boffene handelsgesellschaft\b"), "ohg"),
    (re.compile(r"\baktiengesellschaft\b"), "ag"),
    (re.compile(r"\beingetragene genossenschaft\b"), "eg"),
    (re.compile(r"\bunternehmergesellschaft\b"), "ug"),
)
_AND_CO = re.compile(r"\s*(?:&|und)\s*Co\.?\s*(?:KGaA|KG|OHG)\b")
_SENTENCE_END = re.compile(r"[.!?…]\s+(?=[A-ZÄÖÜ])|\n")
_ADDRESS_CHARS = 120  # how far behind a name its address may stand
_POSTCODE = re.compile(r"(?<![\d.,])\d{5}(?![\d]|[.,]\d)")
# Capitalised words that may follow a company's name without being a part of it: "Muster Geschäftsführer Hans Meier".
_BESIDE_A_NAME = re.compile(
    r"(?:geschäftsführ|vorstand|vorständ|gründer|chef|inhaber|sprecher|leiter|manager|kund|produkt|website|homepage|zentrale|karriere|jobs|impressum|kontakt"
    r"|presse|news|deutschland|germany|europ|branche|ceo|cfo|cto|coo|dr|prof|herr|frau|und|foto|bild|quelle)\w*", re.IGNORECASE)
_SEAT = re.compile(r"[\s,(]*(?:(?:aus|in|mit (?:haupt)?sitz in|mit (?:haupt)?sitz im|from|based in|headquartered in)\s+)?", re.IGNORECASE)
_SEAT_ENTRY = re.compile(r"^(?:Haupts|S)itz\s*:?\s+", re.MULTILINE)  # a line of the table beside an encyclopedia article
_MADE_BY = re.compile(r"\b(?:web\s?design|design|gestaltung|umsetzung|realisierung|programmierung|konzept\w*|hosting|powered)\W{0,3}(?:(?:by|von|durch)\s+)?$", re.IGNORECASE)
_ON_BEHALF = re.compile(r"\b(?:für|im (?:kunden)?auftrag|for|on behalf of)\s+(?:\w+\s+){0,2}$", re.IGNORECASE)


@dataclass(frozen=True)
class ExternalRecord:
    """What another source says about one organisation."""

    name: str  # the current one: a former name often lives on in a sister company at the same address
    addresses: tuple[Site, ...] = ()
    website: str | None = None


@dataclass(frozen=True)
class Verdict:
    matched: bool
    reason: str


def _short(name: str | None) -> str:
    folded = fold_german(name)
    for pattern, short in _LONG_FORMS:
        folded = pattern.sub(short, folded)
    return folded


def name_key(name: str | None) -> str:
    """Equal for spellings of one name: "Herzo Werke GmbH" and "HerzoWerke". The legal form is compared separately."""
    return normalize_name(_short(name)).replace(" ", "")


def form_of(name: str | None) -> str | None:
    form = legal_form(_short(name))
    return "GMBH" if form == "MBH" else form


def names_of(name: str, legal_name: str | None) -> tuple[str, ...]:
    """The names a record may carry. A registered name with its legal form is exact, and then the short name is no
    evidence: "Muster" may just as well be the parent of "Muster Service GmbH"."""
    if form_of(legal_name):
        return (legal_name,)
    return tuple(n for n in (name, legal_name) if n)


def same_name(own: Sequence[str], other: str) -> bool:
    """The same name after normalisation, and legal forms that do not contradict each other."""
    key, form = name_key(other), form_of(other)
    own_forms = {f for f in map(form_of, own) if f}
    return bool(key) and any(name_key(n) == key for n in own) and (form is None or not own_forms or form in own_forms)


def shared_address(own: Sequence[Site], other: Sequence[Site]) -> str | None:
    """The postcode, or the street with number in the same town, that both have. "Hauptstrasse 1" exists everywhere."""
    for a in own:
        for b in other:
            postcode = normalize_postcode(a.postcode)
            if postcode and postcode == normalize_postcode(b.postcode):
                return f"postcode {postcode}"
            street = normalize_street(a.street)
            if any(c.isdigit() for c in street) and street == normalize_street(b.street) and a.town and normalize_city(a.town) == normalize_city(b.town):
                return f"street {a.street}"
    return None


def site_identity(url: str | None, shared_hosts: Sequence[str] = ()) -> str | None:
    """The domain that has one owner. On hosting platforms that is the whole host name, the platform itself has none."""
    host = canonical_domain(url)
    if host is None or host in shared_hosts:
        return None
    return host if any(host.endswith(f".{shared}") for shared in shared_hosts) else registrable_domain(host)


def _brand(domain: str) -> str:
    return domain.split(".")[0].replace("-", "")


def judge(company: CompanyContext, record: ExternalRecord, shared_hosts: Sequence[str] = ()) -> Verdict:
    if not same_name(names_of(company.name, company.legal_name), record.name):
        return Verdict(False, "another name or legal form")
    own, other = site_identity(company.website, shared_hosts), site_identity(record.website, shared_hosts)
    if own and other and own != other and _brand(own) != _brand(other):
        return Verdict(False, f"another website ({other})")
    if address := shared_address(company.sites, record.addresses):
        return Verdict(True, f"same name, {address}")
    if own and own == other:
        known = [s for s in record.addresses if s.postcode or s.town]
        if known and company.sites and not same_town(company.sites, known):
            return Verdict(False, "same name and website, but an address elsewhere")
        return Verdict(True, f"same name, website {own}")
    return Verdict(False, "same name, but no address or website confirms it")


def same_town(own: Sequence[Site], other: Sequence[Site]) -> bool:
    return bool({normalize_city(s.town) for s in own if s.town} & {normalize_city(s.town) for s in other if s.town})


def find_match(
    company: CompanyContext, records: Sequence[T], read: Callable[[T], ExternalRecord], shared_hosts: Sequence[str] = (),
) -> tuple[T | None, str]:
    """The one record that is this company, or None with the reason."""
    if not records:
        return None, "no record of this name"
    verdicts = [(record, judge(company, read(record), shared_hosts)) for record in records]
    matches = [(record, v.reason) for record, v in verdicts if v.matched]
    if len(matches) == 1:
        return matches[0]
    if matches:
        return None, f"ambiguous: {len(matches)} records fit"
    # The most telling reason: a record that had the right name says more than one that did not.
    return None, max((v.reason for _, v in verdicts), key=lambda r: r.startswith("same name"))


def _names_company(mention: str, own_names: Sequence[str], towns: Sequence[str] = ()) -> bool:
    """A name in running text may start with words of the sentence: "Die Muster GmbH". Any other word belongs to it."""
    parts = mention.split()
    for i, word in enumerate(parts):
        if same_name(own_names, " ".join(parts[i:])):
            return True
        if not (word[0].islower() or _SENTENCE_WORD.fullmatch(word) or _COMMON_NOUN.search(word) or _is_from(word, towns)):
            return False
    return False


def _is_from(word: str, towns: Sequence[str]) -> bool:
    """"Musterstadter" in "die Musterstadter Muster GmbH"."""
    folded = fold_german(word)
    return len(folded) > 5 and folded.endswith("er") and any(town.startswith(folded[:-2]) for town in towns)


def _longer_name(company: CompanyContext, text: str) -> str | None:
    """A name that begins like the company's but goes on, without a legal form: "Muster Rexroth", "Muster-Gruppe"."""
    names = [n for n in (company.name, company.legal_name) if n]
    own = {w for n in names for w in normalize_name(_short(n)).split()} | {w for s in company.sites for w in normalize_city(s.town).split()}
    own_group = {w for n in names for w in normalize_name(n).split()} & _GROUP_WORDS
    for name in names:
        words = name.split()
        while len(words) > 1 and not normalize_name(f"x {words[-1]}").removeprefix("x").strip():  # the legal form
            words.pop()
        pattern = r"(?<![\w\-])(?i:" + r"[ \-]".join(map(re.escape, words)) + r")(?P<gap>[ \-])(?P<next>[A-ZÄÖÜ][\w&]*)"
        for hit in re.finditer(pattern, text):
            word = hit["next"]
            folded = normalize_name(word)
            if folded in _GROUP_WORDS and not own_group:
                return hit.group()
            harmless = form_of(word) or folded in own or _BESIDE_A_NAME.fullmatch(word) or _COMMON_NOUN.search(word) or _SENTENCE_WORD.fullmatch(word)
            if hit["gap"] == " " and folded not in _GROUP_WORDS and not harmless:
                return hit.group()
    return None


def _place_behind(company: CompanyContext, behind: str, *, town_is_enough: bool) -> str | None:
    """The address of the company in the text behind its name."""
    folded = f" {normalize_street(behind)} "
    for site in company.sites:
        postcode, street = normalize_postcode(site.postcode), normalize_street(site.street)
        if postcode and postcode in _POSTCODE.findall(behind):
            return f"postcode {postcode}"
        if any(c.isdigit() for c in street) and site.town and all(f" {part} " in folded for part in (street, normalize_street(site.town))):
            return f"street {site.street}"
    if town_is_enough:
        at_once = f"{normalize_street(behind[_SEAT.match(behind).end():])} "
        for site in company.sites:
            if site.town and at_once.startswith(f"{normalize_street(site.town)} "):
                return f"seat in {site.town}"
    return None


def judge_article(company: CompanyContext, text: str, links: Sequence[str] = (), shared_hosts: Sequence[str] = ()) -> Verdict:
    """Whether a press or directory text is about this company. It must name the company in full, name no similar
    organisation, and give its address or link to its website.

    The town alone is an address only if the registered name is known and the town follows it at once: within one
    municipality every registered name must differ clearly from the others (section 30 HGB)."""
    own_names = names_of(company.name, company.legal_name)
    own_words = {w for n in (company.name, company.legal_name) for w in _words(n, company)}
    towns = [normalize_city(s.town) for s in company.sites if s.town]
    is_job = bool(JOB_AD.search(text))
    if is_job and _CLIENT_CUE.search(text):
        return Verdict(False, "a recruiter's advertisement for a client")
    found = organisations(text)
    mentions: list[tuple[str, str]] = []  # the company's full name, and the text behind it that may hold its address
    for i, (start, end, name) in enumerate(found):
        if more := _AND_CO.match(text, end):
            name, end = name + more.group(), more.end()
        if not _names_company(name, own_names, towns):
            if own_words & set(_words(name, company)):
                return Verdict(False, f"also names a similar organisation: {name}")
        elif form_of(name):
            if is_job and _ON_BEHALF.search(text[max(0, start - 60): start]):
                return Verdict(False, "an advertisement by somebody else on behalf of the company")
            following = found[i + 1][0] if i + 1 < len(found) else len(text)
            behind = text[end: max(end, min(following, end + _ADDRESS_CHARS))]
            mentions.append((name, _SENTENCE_END.split(behind, maxsplit=1)[0]))
    if not mentions:
        return Verdict(False, "does not give the full name of the company")
    if len({form_of(name) for name, _ in mentions}) > 1:
        return Verdict(False, "ambiguous: names several legal forms")
    if longer := _longer_name(company, text):
        return Verdict(False, f"also names a similar organisation: {longer}")
    own = site_identity(company.website, shared_hosts)
    if own and own in {site_identity(link, shared_hosts) for link in links}:
        return Verdict(True, f"full name, links to {own}")
    for _, behind in mentions:
        if place := _place_behind(company, behind, town_is_enough=_is_registered(company)):
            return Verdict(True, f"full name, {place}")
    return Verdict(False, "full name, but no address or website confirms it")


def _is_registered(company: CompanyContext) -> bool:
    return bool(form_of(company.legal_name) or form_of(company.name))


def judge_profile(company: CompanyContext, title: str, text: str, links: Sequence[str] = (), shared_hosts: Sequence[str] = ()) -> Verdict:
    """Whether an encyclopedia article or profile is about this company. Its title is the name of one organisation, so
    former names and subsidiaries in the text do not make it another one. An address or link must still confirm it."""
    own_names = names_of(company.name, company.legal_name)
    if not same_name(own_names, title):
        return Verdict(False, f"is about {title}")
    own = site_identity(company.website, shared_hosts)
    if own and own in {site_identity(link, shared_hosts) for link in links}:
        return Verdict(True, f"the title, links to {own}")
    towns = [normalize_city(s.town) for s in company.sites if s.town]
    found = organisations(text)
    for i, (_, end, name) in enumerate(found):
        if more := _AND_CO.match(text, end):
            name, end = name + more.group(), more.end()
        if form_of(name) and _names_company(name, own_names, towns):
            following = found[i + 1][0] if i + 1 < len(found) else len(text)
            behind = _SENTENCE_END.split(text[end: max(end, min(following, end + _ADDRESS_CHARS))], maxsplit=1)[0]
            places = [behind, *(text[hit.end(): hit.end() + _ADDRESS_CHARS] for hit in _SEAT_ENTRY.finditer(text))]
            for place in filter(None, (_place_behind(company, p, town_is_enough=_is_registered(company)) for p in places)):
                return Verdict(True, f"the title and full name, {place}")
    return Verdict(False, "has the right title, but no address or website confirms it")


def judge_imprint(company: CompanyContext, text: str) -> Verdict:
    """Whether an imprint names this company as the owner of the website: the first organisation in it must be the company
    with its legal form, followed by its postcode, street or town. Web designers and parent companies come later."""
    found = organisations(text)
    if not found:
        return Verdict(False, "the imprint names no organisation with a legal form")
    own_names = names_of(company.name, company.legal_name)
    towns = [normalize_city(s.town) for s in company.sites if s.town]
    for i, (start, end, name) in enumerate(found):
        if more := _AND_CO.match(text, end):
            name, end = name + more.group(), more.end()
        if _MADE_BY.search(text[max(0, start - 60): start]):
            return Verdict(False, f"the imprint names {name} only as the maker of the website")
        if not _names_company(name, own_names, towns) or not form_of(name):
            return Verdict(False, f"the imprint names {name} first")
        following = found[i + 1][0] if i + 1 < len(found) else len(text)
        behind = text[end: max(end, min(following, end + 2 * _ADDRESS_CHARS))]
        if place := _place_behind(company, behind, town_is_enough=False):
            return Verdict(True, f"imprint names {name}, {place}")
        folded = f" {normalize_street(behind)} "
        for site in company.sites:
            if site.town and f" {normalize_street(site.town)} " in folded:
                return Verdict(True, f"imprint names {name}, town {site.town}")
    return Verdict(False, "the imprint names the company, but with no address known here")
