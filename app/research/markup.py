"""What a web page says besides its text: links, date, JSON-LD, reservation. Contact details are removed here."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from app.db.base import utc_now
from app.discovery.website import parse_page
from app.research.text import clean

REMOVED = "[removed]"
STRUCTURED_MAX_BYTES = 20_000
# schema.org: Organization, LocalBusiness and the subtypes that employers use.
_ORGANISATIONS = frozenset("""
Organization Corporation LocalBusiness OnlineBusiness OnlineStore NGO Airline Consortium Cooperative EducationalOrganization
CollegeOrUniversity School GovernmentOrganization MedicalOrganization Hospital MedicalClinic Dentist Pharmacy Physician DiagnosticLab
VeterinaryCare NewsMediaOrganization ResearchOrganization ResearchProject SportsOrganization WorkersUnion FundingScheme Project
AccountingService AutomotiveBusiness AutoBodyShop AutoDealer AutoPartsStore AutoRental AutoRepair MotorcycleDealer ChildCare DryCleaningOrLaundry
EmergencyService EmploymentAgency EntertainmentBusiness FinancialService BankOrCreditUnion InsuranceAgency FoodEstablishment Bakery Brewery
CafeOrCoffeeShop FastFoodRestaurant Restaurant Winery Distillery GovernmentOffice HealthAndBeautyBusiness HealthClub HomeAndConstructionBusiness
Electrician GeneralContractor HVACBusiness HousePainter Locksmith MovingCompany Plumber RoofingContractor InternetCafe LegalService Attorney
Notary Library LodgingBusiness Hotel MedicalBusiness ProfessionalService RadioStation RealEstateAgent RecyclingCenter SelfStorage ShoppingCenter
SportsActivityLocation Store BookStore ClothingStore ComputerStore ConvenienceStore DepartmentStore ElectronicsStore Florist FurnitureStore
GardenStore GroceryStore HardwareStore HobbyShop HomeGoodsStore JewelryStore LiquorStore OfficeEquipmentStore OutletStore ShoeStore SportingGoodsStore
TireShop ToyStore WholesaleStore TelevisionStation TravelAgency
""".split())
_DATED_PAGES = frozenset({"Article", "NewsArticle", "BlogPosting", "TechArticle", "Report", "WebPage", "PressRelease", "ItemPage", "AboutPage"})
_CONTACT_KEYS = frozenset({"email", "telephone", "faxnumber", "contactpoint", "contactpoints", "review", "reviews"})

# Texts are untrusted and long: every pattern starts at a word start and has bounded repeats, so none can stall.
_EMAIL = re.compile(r"(?<![\w.+\-])[\w.+\-]{1,80}\s?(?:@(?:[^\w\s@]{1,3}@)?|\(at\)|\[at\]|\{at\}|\(ät\)|\[ät\])\s?[\w\-]{1,80}(?:\s?(?:\.|\(dot\)|\[dot\]|\(punkt\)|\[punkt\])\s?[\w\-]{1,80}){1,6}", re.IGNORECASE)
_DIGITS = r"[ \t\xa0]{0,3}(?:[/()\-–.·|][ \t\xa0]{0,3}){0,3}\d"
# A number is a telephone number after a word that says so, with a country code, or as an area code with a leading 0.
_PHONES = (
    re.compile(rf"(?P<keep>\b(?:Tel(?:efon|efax|\.|:)?|Fon|Phone|Fax|Telefax|Mobil(?:e|funk|telefon)?|Handy|Hotline|Durchwahl|Zentrale|Rufnummer|Call us|WhatsApp)"
               rf"(?:nummer)?[ \t.:]*(?:\(?[A-Za-z ]{{1,12}}\)?[ \t:]*)?)(?:\+|\(?0|\d)(?:{_DIGITS}){{4,17}}", re.IGNORECASE),
    re.compile(rf"(?P<keep>)(?<![\w+])(?:\+|00)[1-9](?:{_DIGITS}){{7,16}}(?!\d)"),
    re.compile(r"(?P<keep>)(?<![\w.,/\-])\(?0[1-9]\d{1,3}\)?[ \t\xa0]*[/\-– ][ \t\xa0]*\d(?:[ \t\xa0\-–/]{0,3}\d){4,11}(?![\d.,]\d)"),
)
_DATE_LIKE = re.compile(r"^\(?0?\d{1,2}[-/ ]\d{1,2}[-/ ]\d{2,4}$")


def redact(text: str) -> str:
    """The text without email addresses and telephone numbers, and without broken characters that cannot be stored."""
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    text = _EMAIL.sub(REMOVED, text)
    for pattern in _PHONES:
        text = pattern.sub(lambda m: m.group() if _DATE_LIKE.match(m.group()) else m.group("keep") + REMOVED, text)
    return text


@dataclass(frozen=True)
class PageContent:
    text: str
    title: str = ""
    description: str = ""
    links: tuple[tuple[str, str], ...] = ()  # absolute address, link text
    canonical: str | None = None
    reserved: bool = False
    published_on: str | None = None
    published_method: str | None = None
    structured_data: str | None = None


@dataclass
class _Head:
    base: str | None = None
    canonical: str | None = None
    reserved: bool = False
    published: str | None = None
    scripts: list[str] = field(default_factory=list)
    times: list[tuple[int, str]] = field(default_factory=list)  # position in the text, value
    headline: tuple[int, int] | None = None


class _HeadParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found = _Head()
        self._position = 0
        self._script: list[str] | None = None
        self._h1: int | None = None
        self._ignored = 0

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "script":
            self._script = [] if "ld+json" in a.get("type", "").lower() else None
        if tag in ("script", "style"):
            self._ignored += 1
        elif tag == "base" and self.found.base is None:
            self.found.base = a.get("href")
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.found.canonical = self.found.canonical or a.get("href")
        elif tag == "meta":
            name = (a.get("name") or a.get("property") or a.get("http-equiv") or "").strip().lower()
            if name == "tdm-reservation" and a.get("content", "").strip() == "1":
                self.found.reserved = True
            elif name == "article:published_time":
                self.found.published = self.found.published or a.get("content")
        elif tag == "time" and a.get("datetime"):
            self.found.times.append((self._position, a["datetime"]))
        elif tag == "h1" and self.found.headline is None:
            self._h1 = self._position

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._ignored = max(0, self._ignored - 1)
        if tag == "script" and self._script is not None:
            self.found.scripts.append("".join(self._script))
            self._script = None
        elif tag == "h1" and self._h1 is not None and self.found.headline is None:
            self.found.headline = (self._h1, self._position)

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
        elif not self._ignored:
            self._position += len(data.strip())


def _objects(value: object, depth: int = 0) -> list[dict]:
    """All JSON-LD objects of a script, outer ones first."""
    if depth > 8:
        return []
    if isinstance(value, list):
        return [o for item in value[:500] for o in _objects(item, depth + 1)]
    if isinstance(value, dict):
        return [value] + [o for item in value.values() if isinstance(item, (dict, list)) for o in _objects(item, depth + 1)]
    return []


def _types(item: dict) -> set[str]:
    kinds = item.get("@type")
    return {str(k).rsplit("/", 1)[-1].removeprefix("schema:") for k in (kinds if isinstance(kinds, list) else [kinds]) if k}


def _without_contacts(value: object, depth: int = 0) -> object:
    if depth > 8:
        return None
    if isinstance(value, dict):
        return {str(k): _without_contacts(v, depth + 1) for k, v in value.items() if str(k).lower().removeprefix("schema:") not in _CONTACT_KEYS}
    if isinstance(value, list):
        return [_without_contacts(v, depth + 1) for v in value]
    return redact(value) if isinstance(value, str) else value


def structured_excerpt(objects: list[dict]) -> str | None:
    """Organisations as JSON, at most 20 KB. Objects that do not fit are left out whole."""
    kept: list[str] = []
    size, seen = 2, set()
    for item in objects:
        if id(item) in seen or not _types(item) & _ORGANISATIONS:
            continue
        seen |= {id(o) for o in _objects(item)}  # what lies inside is already part of this one
        text = json.dumps(_without_contacts(item), ensure_ascii=False, sort_keys=True).encode("utf-8", errors="replace").decode("utf-8")
        cost = len(text.encode("utf-8")) + 2
        if size + cost <= STRUCTURED_MAX_BYTES and text not in kept:
            kept.append(text)
            size += cost
    return f"[{', '.join(kept)}]" if kept else None


def parse_date(value: object) -> str | None:
    """An ISO date from a machine-readable value, if it is a possible publication date."""
    match = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})(?!\d)", value) if isinstance(value, str) else None
    if not match:
        return None
    try:
        day = date(*map(int, match.groups()))
    except ValueError:
        return None
    return day.isoformat() if date(1995, 1, 1) <= day <= (utc_now() + timedelta(days=1)).date() else None


def date_in_path(url: str) -> str | None:
    """A date in the address. Year and month alone stay "2025-03": no day is invented."""
    path = urlsplit(url).path
    if match := re.search(r"(?<!\d)((?:19|20)\d\d)[/\-_]([01]\d)[/\-_]([0-3]\d)(?!\d)", path):
        return parse_date("-".join(match.groups()))
    if match := re.search(r"/((?:19|20)\d\d)/(0?[1-9]|1[0-2])(?=/)", path):
        month = f"{match.group(1)}-{int(match.group(2)):02d}"
        return month if parse_date(month + "-01") else None
    return None


def _from_json_ld(objects: list[dict]) -> str | None:
    """The date of the page itself. A list of several articles has none."""
    dates = {d for o in objects if _types(o) & _DATED_PAGES and (d := parse_date(o.get("datePublished")))}
    dates = dates or {d for o in objects if "JobPosting" in _types(o) and (d := parse_date(o.get("datePosted")))}
    return dates.pop() if len(dates) == 1 else None


def _beside_headline(head: _Head) -> str | None:
    if head.headline is None:
        return None
    start, end = head.headline
    near = [(min(abs(start - at), abs(at - end)), d) for at, value in head.times if start - 200 <= at <= end + 200 and (d := parse_date(value))]
    return min(near)[1] if near else None


def read_page(body: str, url: str) -> PageContent:
    head_parser = _HeadParser()
    try:
        head_parser.feed(body[:1_500_000])
    except Exception:  # malformed markup must never fail a run
        pass
    head = head_parser.found
    if head.reserved:
        return PageContent(text="", reserved=True)
    objects: list[dict] = []
    for script in head.scripts[:30]:
        try:
            objects += _objects(json.loads(script, strict=False))
        except (ValueError, RecursionError):
            continue
    page = parse_page(body)
    published = method = None
    for method, value in (
        ("json-ld", _from_json_ld(objects)), ("meta", parse_date(head.published)), ("time", _beside_headline(head)), ("path", date_in_path(url)),
    ):
        if value:
            published = value
            break
    base = _join(url, head.base) or url
    links = tuple(dict.fromkeys((joined, redact(" ".join(text.split())[:200])) for href, text in page.links if (joined := _join(base, href))))
    return PageContent(
        text=clean(redact(clean(page.text))), title=redact(clean(page.title))[:200], description=redact(clean(page.description))[:400],
        links=links, canonical=_join(base, head.canonical), published_on=published, published_method=method if published else None,
        structured_data=structured_excerpt(objects),
    )


def _join(base: str, href: str | None) -> str | None:
    """An absolute web address, or None for mail, telephone, script and broken links."""
    if not href or href.strip().startswith("#"):
        return None
    try:
        joined = urljoin(base, href.strip())
        parts = urlsplit(joined)
        return joined if parts.scheme in ("http", "https") and parts.hostname else None
    except ValueError:
        return None
