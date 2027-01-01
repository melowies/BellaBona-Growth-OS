"""Candidate processing: geography and relevance checks, duplicate detection and persistence.

Three real stages, each reported separately by the runner:
  1. ``prepare``  - normalise, measure distance, drop out-of-radius records, classify and exclude;
  2. ``Deduper``  - decide which records describe the same company (and which are distinct branches);
  3. ``Persister`` - write companies, locations and evidence idempotently, keeping every source.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.db.base import utc_now
from app.db.models import (
    Campaign,
    Company,
    CompanyLocation,
    ResearchEvidence,
    company_dedupe_key,
)
from app.db.models.enums import (
    ConfidenceLevel,
    ExtractionMethod,
    PipelineStage,
    VerificationStatus,
)
from app.discovery import verdicts
from app.discovery.classify import classify
from app.discovery.employees import SCOPE_LABELS, field_name as employee_field, normalise_scope
from app.discovery.config import DiscoveryConfig
from app.discovery.icp import campaign_criteria
from app.discovery.geo import distance_from_center, haversine_km, is_reliable_coordinate
from app.discovery.normalize import (
    address_key,
    canonical_domain,
    display_street,
    has_complete_address,
    normalize_city,
    normalize_name,
    normalize_postcode,
    normalize_street,
    normalize_website,
    name_similarity,
)
from app.discovery.status import refresh_company_status
from app.discovery.types import Classification, RawCandidate

UNKNOWN_CITY = "Unknown"
PROXIMITY_KM = 0.12
GRID = 0.002  # ~220 m cells for the spatial lookup


@dataclass
class Criteria:
    radius_km: float = 25
    min_employees: int = 50
    industries: list[str] = field(default_factory=list)  # industry group keys; empty = priority groups
    target: int = 50
    language: str = "de"
    stop_at_target: bool = False
    include_unknown_employees: bool = True
    max_saved: int = 600
    check_websites: bool = True  # off for city research, which reads the sites of the chosen companies itself

    def as_dict(self) -> dict:
        return {
            "radius_km": self.radius_km, "min_employees": self.min_employees, "industries": list(self.industries),
            "target": self.target, "language": self.language, "stop_at_target": self.stop_at_target,
            "include_unknown_employees": self.include_unknown_employees, "max_saved": self.max_saved,
            "check_websites": self.check_websites,
        }

    @staticmethod
    def from_dict(data: dict | None, defaults: DiscoveryConfig) -> Criteria:
        d = data or {}
        return Criteria(
            radius_km=float(d.get("radius_km", defaults.defaults.radius_km)),
            min_employees=int(d.get("min_employees", defaults.defaults.min_onsite_employees)),
            industries=list(d.get("industries") or []),
            target=int(d.get("target", defaults.defaults.target_companies)),
            language=str(d.get("language", defaults.defaults.language)),
            stop_at_target=bool(d.get("stop_at_target", False)),
            include_unknown_employees=bool(d.get("include_unknown_employees", True)),
            max_saved=int(d.get("max_saved", defaults.defaults.max_saved_per_run)),
            check_websites=bool(d.get("check_websites", True)),
        )


@dataclass
class Prepared:
    raw: RawCandidate
    name: str
    name_norm: str
    domain: str | None
    website: str | None
    street: str | None
    housenumber: str | None
    postcode: str | None
    city: str | None
    lat: float | None
    lon: float | None
    distance_km: float | None
    coord_ok: bool
    classification: Classification
    addr_key: str
    excluded: bool = False
    exclusion_reason: str | None = None
    persist_excluded: bool = False
    exclusion_category: str | None = None

    @property
    def street_display(self) -> str | None:
        return display_street(self.street, self.housenumber)


@dataclass
class Dropped:
    reason: str  # "outside_radius" | "excluded" | "invalid"
    detail: str
    name: str = ""


def prepare(
    raw: RawCandidate,
    *,
    center: tuple[float, float],
    criteria: Criteria,
    cfg: DiscoveryConfig,
    city_norm: str,
) -> Prepared | Dropped:
    """Normalise one raw record and apply geography and relevance rules.

    Company-level rules that need all the evidence (published employee counts, selected industries) are
    applied later by `refresh_company_status`; here only record-level facts decide.
    """
    name = " ".join((raw.name or "").split())
    if len(name) < 2:
        return Dropped("invalid", "missing company name")
    blocked = set(cfg.non_company_domains)
    website = normalize_website(raw.website)
    domain = canonical_domain(website, blocked) if website else None
    if website and domain is None:
        website = None  # aggregator/social profile is not an official company website
    postcode = normalize_postcode(raw.postcode)
    lat, lon = (raw.lat, raw.lon) if is_reliable_coordinate(raw.lat, raw.lon) else (None, None)
    distance = distance_from_center(lat, lon, center[0], center[1])
    if distance is not None and distance > criteria.radius_km:
        return Dropped("outside_radius", f"{distance:.1f} km from centre", name)
    if distance is None:
        # Without coordinates the record only stays if its own address says it is in the search city.
        if not raw.city or normalize_city(raw.city) != city_norm:
            return Dropped("outside_radius", "no coordinates and no address in the search city", name)
    cls = classify(raw, cfg)
    return Prepared(
        raw=raw, name=name, name_norm=normalize_name(name, set(cfg.legal_suffixes)), domain=domain, website=website,
        street=(raw.street or None), housenumber=(raw.housenumber or None), postcode=postcode,
        city=(raw.city or None), lat=lat, lon=lon, distance_km=distance, coord_ok=distance is not None,
        classification=cls, addr_key=address_key(raw.street, postcode, raw.city, raw.housenumber),
        excluded=cls.excluded, exclusion_reason=cls.exclusion_reason, persist_excluded=cls.persist_when_excluded,
        exclusion_category=cls.exclusion_category,
    )


# ============================================================================ deduplication
@dataclass
class Group:
    """One company: an existing database row or a new one planned in this run."""

    company_id: int | None
    name: str
    name_norm: str
    domains: set[str] = field(default_factory=set)
    cities: set[str] = field(default_factory=set)
    addr_keys: set[str] = field(default_factory=set)
    points: list[tuple[float, float]] = field(default_factory=list)
    members: list[Prepared] = field(default_factory=list)
    excluded: bool = False
    from_existing: bool = False
    foreign: bool = False  # belongs to another campaign: matched for dedup, never written


def is_subsidiary_pattern(a_norm: str, b_norm: str) -> bool:
    """True when one normalised name is a strict word-prefix of the other ("siemens" / "siemens healthineers").

    Such pairs are typically a parent and a subsidiary: separate legal entities that must not be merged
    merely because they share a website domain, an address or a location.
    """
    a, b = a_norm.split(), b_norm.split()
    if not a or not b or a == b:
        return False
    short, long = (a, b) if len(a) < len(b) else (b, a)
    return len(short) < len(long) and long[: len(short)] == short


class Deduper:
    """Decides whether a prepared record belongs to a known company, with explicit reasons.

    A match requires evidence beyond a shared parent domain or a similar name:
      1. same normalised name and same (or unknown) city and, when both have coordinates, within 5 km;
      2. same canonical website domain AND similar name (>= 0.6) - a shared parent domain alone never merges;
      3. same street address and postcode AND similar name (>= 0.75);
      4. within ~120 m AND near-identical name (>= 0.85).
    Records of the same company at a different address stay separate locations of one company.
    """

    def __init__(self, cfg: DiscoveryConfig) -> None:
        self.cfg = cfg
        self.groups: list[Group] = []
        self._by_name: dict[str, list[Group]] = {}
        self._by_domain: dict[str, list[Group]] = {}
        self._by_addr: dict[str, list[Group]] = {}
        self._grid: dict[tuple[int, int], list[Group]] = {}

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return int(lat // GRID), int(lon // GRID)

    def _register(self, group: Group, p: Prepared) -> None:
        if p.domain and p.domain not in group.domains:
            group.domains.add(p.domain)
            self._by_domain.setdefault(p.domain, []).append(group)
        if p.addr_key.split("|")[0] and p.addr_key not in group.addr_keys:
            group.addr_keys.add(p.addr_key)
            self._by_addr.setdefault(p.addr_key, []).append(group)
        if p.city:
            group.cities.add(normalize_city(p.city))
        if p.lat is not None and p.lon is not None:
            group.points.append((p.lat, p.lon))
            self._grid.setdefault(self._cell(p.lat, p.lon), []).append(group)

    def seed(self, company: Company, *, foreign: bool = False) -> None:
        """Load an existing company (and all its locations) so repeated runs are idempotent."""
        group = Group(
            company_id=company.id, name=company.name,
            name_norm=normalize_name(company.name, set(self.cfg.legal_suffixes)), from_existing=True,
            foreign=foreign,
        )
        self.groups.append(group)
        self._by_name.setdefault(group.name_norm, []).append(group)
        if company.domain:
            group.domains.add(company.domain)
            self._by_domain.setdefault(company.domain, []).append(group)
        for loc in company.locations:
            if loc.city:
                group.cities.add(normalize_city(loc.city))
            key = address_key(loc.street, loc.postal_code, loc.city)
            if key.split("|")[0] and key not in group.addr_keys:
                group.addr_keys.add(key)
                self._by_addr.setdefault(key, []).append(group)
            if loc.latitude is not None and loc.longitude is not None:
                group.points.append((loc.latitude, loc.longitude))
                self._grid.setdefault(self._cell(loc.latitude, loc.longitude), []).append(group)

    def _same_name_group(self, p: Prepared) -> Group | None:
        city = normalize_city(p.city) if p.city else ""
        for group in self._by_name.get(p.name_norm, []):
            if city and group.cities and city not in group.cities:
                continue
            if p.lat is not None and group.points:
                if min(haversine_km(p.lat, p.lon, a, b) for a, b in group.points) > 5.0:
                    continue
            return group
        return None

    def find(self, p: Prepared) -> tuple[Group | None, str | None]:
        group = self._same_name_group(p)
        if group:
            return group, "same name"
        if p.domain:
            for g in self._by_domain.get(p.domain, []):
                if is_subsidiary_pattern(p.name_norm, g.name_norm):
                    continue
                if name_similarity(p.name, g.name, set(self.cfg.legal_suffixes)) >= 0.6:
                    return g, "same website domain and similar name"
        if p.addr_key.split("|")[0]:
            for g in self._by_addr.get(p.addr_key, []):
                if is_subsidiary_pattern(p.name_norm, g.name_norm):
                    continue
                if name_similarity(p.name, g.name, set(self.cfg.legal_suffixes)) >= 0.75:
                    return g, "same address and similar name"
        if p.lat is not None and p.lon is not None:
            ci, cj = self._cell(p.lat, p.lon)
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    for g in self._grid.get((ci + di, cj + dj), []):
                        if is_subsidiary_pattern(p.name_norm, g.name_norm):
                            continue
                        if name_similarity(p.name, g.name, set(self.cfg.legal_suffixes)) < 0.85:
                            continue
                        if min(haversine_km(p.lat, p.lon, a, b) for a, b in g.points) <= PROXIMITY_KM:
                            return g, "nearby location and near-identical name"
        return None, None

    def add(self, p: Prepared) -> tuple[Group, bool, str | None]:
        """Assign `p` to a group. Returns (group, is_duplicate, reason)."""
        group, reason = self.find(p)
        duplicate = group is not None
        if group is None:
            group = Group(company_id=None, name=p.name, name_norm=p.name_norm, excluded=p.excluded)
            self.groups.append(group)
            self._by_name.setdefault(p.name_norm, []).append(group)
        elif group.excluded and not p.excluded:
            group.excluded = False
        group.members.append(p)
        self._register(group, p)
        return group, duplicate, reason


# ============================================================================ persistence
def evidence_fingerprint(company_id: int, field_name: str, source_url: str, excerpt: str) -> str:
    raw = "|".join([str(company_id), field_name.strip().lower(), source_url.strip().lower(), " ".join(excerpt.lower().split())])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


_EXTRACTION = {
    "directory_public": ExtractionMethod.DIRECTORY_PUBLIC,
    "register_public": ExtractionMethod.REGISTER_PUBLIC,
    "website_imprint": ExtractionMethod.WEBSITE_IMPRINT,
}
_VERIFICATION = {
    "verified": VerificationStatus.VERIFIED,
    "estimated": VerificationStatus.ESTIMATED,
    "inferred": VerificationStatus.INFERRED,
    "unknown": VerificationStatus.UNKNOWN,
}


def add_evidence_row(
    session: Session,
    company_id: int,
    *,
    field_name: str,
    source_url: str,
    excerpt: str,
    value_text: str | None,
    verification: VerificationStatus,
    extraction: ExtractionMethod,
    confidence: ConfidenceLevel | None = None,
    location_id: int | None = None,
    retrieved_at: datetime | None = None,
) -> bool:
    """Insert one evidence row unless the same field/source/excerpt already exists. Returns True when new."""
    fingerprint = evidence_fingerprint(company_id, field_name, source_url, excerpt)
    # Rows added but not flushed yet are invisible to the query: one page can state the same sentence twice.
    if any(isinstance(row, ResearchEvidence) and row.company_id == company_id and row.fingerprint == fingerprint
           for row in session.new):
        return False
    if session.scalar(
        select(ResearchEvidence.id).where(
            ResearchEvidence.company_id == company_id, ResearchEvidence.fingerprint == fingerprint
        )
    ) is not None:
        return False
    session.add(
        ResearchEvidence(
            company_id=company_id, location_id=location_id, field_name=field_name, value_text=value_text,
            source_url=source_url[:1000], excerpt=excerpt, retrieved_at=retrieved_at or utc_now(),
            verification_status=verification, extraction_method=extraction, confidence_level=confidence,
            fingerprint=fingerprint,
        )
    )
    return True


@dataclass
class SaveOutcome:
    created: int = 0
    updated: int = 0
    locations_added: int = 0
    evidence_added: int = 0
    company_ids: list[int] = field(default_factory=list)


def location_key(p: Prepared) -> str:
    street_part = p.addr_key.split("|")[0]
    if street_part:
        return p.addr_key
    if p.lat is not None and p.lon is not None:
        return f"coord:{p.lat:.4f},{p.lon:.4f}"
    return "|".join(["", p.postcode or "", normalize_city(p.city)])


class Persister:
    def __init__(self, session: Session, *, campaign_id: int, run_id: int, cfg: DiscoveryConfig,
                 criteria: Criteria, country: str, now: datetime | None = None) -> None:
        self.session = session
        self.campaign_id = campaign_id
        self.run_id = run_id
        self.cfg = cfg
        self.criteria = criteria
        self.country = country
        self.now = now or utc_now()
        self.icp_criteria = campaign_criteria(session, session.get(Campaign, campaign_id), cfg, run_id=run_id)
        # Classification verdicts seen in THIS run, across all providers. A company is excluded by
        # classification only when every record describing it was excluded.
        self.active_seen: set[int] = set()
        self.excluded_seen: dict[int, tuple[str, str]] = {}
        self.preexisting: set[int] = set(
            session.scalars(select(Company.id).where(Company.campaign_id == campaign_id))
        )

    # ------------------------------------------------------------------ company level
    def _load(self, company_id: int) -> Company:
        return self.session.scalar(
            select(Company).where(Company.id == company_id).options(selectinload(Company.locations))
        )

    def _create_company(self, first: Prepared) -> tuple[Company, bool]:
        city = first.city or UNKNOWN_CITY
        legal = first.raw.legal_name
        key = company_dedupe_key(first.name, city)
        existing = self.session.scalar(
            select(Company).where(Company.campaign_id == self.campaign_id, Company.dedupe_key == key)
            .options(selectinload(Company.locations))
        )
        if existing is not None:
            return existing, False
        cls = first.classification
        company = Company(
            campaign_id=self.campaign_id,
            name=first.name[:200],
            legal_name=(legal or None),
            website=first.website,
            domain=first.domain,
            industry=cls.industry,
            industry_confidence=cls.confidence,
            industry_reason=(cls.reason or "")[:300] or None,
            industry_original=cls.industry,
            business_category=cls.business_category[:200],
            street=first.street_display,
            postal_code=first.postcode,
            city=city[:80],
            country=first.raw.country if first.raw.country and len(first.raw.country) > 2 else self.country,
            dedupe_key=key,
            group_key=first.name_norm[:300],
            is_simulated=False,
            source_url=first.raw.source_url,
            discovery_source=first.raw.source,
            discovered_at=self.now,
            discovery_status="new",
            pipeline_stage=PipelineStage.DISCOVERED,
            verification_status=VerificationStatus.UNKNOWN,
            first_run_id=self.run_id,
            last_run_id=self.run_id,
        )
        self.session.add(company)
        self.session.flush()
        self.session.refresh(company, ["locations"])
        return company, True

    def _ensure_location(self, company: Company, p: Prepared) -> tuple[CompanyLocation | None, bool]:
        centroid = p.raw.coord_precision == "place"
        if centroid and company.locations:
            # A place centre is not a site: never add it next to a real location.
            return None, False
        key = location_key(p)
        for loc in company.locations:
            if loc.dedupe_key == key:
                self._enrich_location(loc, p)
                return loc, False
            if (
                p.lat is not None and loc.latitude is not None and not centroid
                and haversine_km(p.lat, p.lon, loc.latitude, loc.longitude) <= PROXIMITY_KM
            ):
                self._enrich_location(loc, p)
                return loc, False
        label = p.street_display or (f"{p.postcode} {p.city}".strip() if (p.postcode or p.city) else None)
        label = label or ("Site near " + f"{p.lat:.3f}, {p.lon:.3f}" if p.lat is not None else "Location unknown")
        confidence, note = location_confidence(p)
        loc = CompanyLocation(
            company_id=company.id, label=label[:120], street=p.street_display, postal_code=p.postcode,
            city=p.city, country=p.raw.country, latitude=p.lat, longitude=p.lon, dedupe_key=key[:300],
            distance_km=p.distance_km, coordinate_quality=(p.raw.coord_precision if p.coord_ok else None),
            source_key=p.raw.source, is_headquarters=bool(p.raw.extra.get("headquarters")) and not centroid,
            location_employee_count=p.raw.employees if normalise_scope(p.raw.employees_scope) == "location" else None,
            location_confidence=confidence, location_note=note,
        )
        self.session.add(loc)
        self.session.flush()
        company.locations.append(loc)
        return loc, True

    @staticmethod
    def _enrich_location(loc: CompanyLocation, p: Prepared) -> None:
        if loc.street is None and p.street_display:
            loc.street = p.street_display
        if loc.postal_code is None and p.postcode:
            loc.postal_code = p.postcode
        if loc.city is None and p.city:
            loc.city = p.city
        if loc.latitude is None and p.lat is not None:
            loc.latitude, loc.longitude = p.lat, p.lon
            loc.distance_km, loc.coordinate_quality = p.distance_km, p.raw.coord_precision
        if loc.location_employee_count is None and normalise_scope(p.raw.employees_scope) == "location":
            loc.location_employee_count = p.raw.employees
        if p.raw.extra.get("headquarters") and p.raw.coord_precision != "place":
            loc.is_headquarters = True
        confidence, note = location_confidence(p, street=loc.street)
        if CONFIDENCE_RANK.get(confidence, 0) > CONFIDENCE_RANK.get(loc.location_confidence or "none", 0):
            loc.location_confidence, loc.location_note = confidence, note

    def _record_evidence(self, company: Company, loc: CompanyLocation | None, p: Prepared) -> int:
        raw = p.raw
        added = 0
        loc_id = loc.id if loc is not None else None
        verification = _VERIFICATION.get(raw.verification, VerificationStatus.INFERRED)
        extraction = _EXTRACTION.get(raw.extraction, ExtractionMethod.DIRECTORY_PUBLIC)
        common = dict(source_url=raw.source_url, verification=verification, extraction=extraction,
                      confidence=ConfidenceLevel.MEDIUM, retrieved_at=self.now)
        added += add_evidence_row(
            self.session, company.id, field_name=f"discovery:{raw.source}", excerpt=raw.excerpt or f"Listed by {raw.source}",
            value_text=raw.name, location_id=loc_id, **common,
        )
        if p.street_display or p.postcode:
            addr = ", ".join(x for x in [p.street_display, " ".join(y for y in [p.postcode, p.city] if y)] if x)
            added += add_evidence_row(
                self.session, company.id, field_name="address", excerpt=f"{raw.source} lists address: {addr}",
                value_text=addr, location_id=loc_id, **common,
            )
        if p.coord_ok:
            precision = {"place": "the centre of the headquarters city (not the company's building)",
                         "item": "an item position (building not verified)"}.get(raw.coord_precision, "this site")
            added += add_evidence_row(
                self.session, company.id, field_name="coordinates",
                excerpt=f"{raw.source} places {precision} at {p.lat:.5f}, {p.lon:.5f} ({p.distance_km:.1f} km from the search centre)",
                value_text=f"{p.lat:.5f},{p.lon:.5f}", location_id=loc_id, **common,
            )
        if p.website:
            added += add_evidence_row(
                self.session, company.id, field_name="website", excerpt=f"{raw.source} lists website {p.website}",
                value_text=p.website, location_id=loc_id, **common,
            )
        if raw.employees is not None:
            scope = normalise_scope(raw.employees_scope)
            added += add_evidence_row(
                self.session, company.id, field_name=employee_field(scope),
                excerpt=raw.employee_info or f"{raw.source} publishes {raw.employees} employees ({SCOPE_LABELS[scope]})",
                value_text=str(raw.employees), location_id=loc_id,
                **{**common, "verification": VerificationStatus.ESTIMATED},
            )
        return added

    # ------------------------------------------------------------------ public API
    def save_group(self, group: Group, members: list[Prepared] | None = None) -> tuple[Company, bool, int, int]:
        """Persist the given members (default: all) of a group.

        Returns (company, created, locations_added, evidence_added). `created` is True only when this call
        inserted the company; a company that already existed in the campaign is "updated".
        """
        members = sorted(
            list(group.members if members is None else members),
            key=lambda m: (m.raw.coord_precision == "place", m.excluded),
        )
        if group.company_id is not None:
            company = self._load(group.company_id)
            created = False
        else:
            first = next((m for m in members if not m.excluded), members[0])
            company, created = self._create_company(first)
            group.company_id = company.id
        locs_added = evid_added = 0
        for p in members:
            loc, loc_new = self._ensure_location(company, p)
            locs_added += int(loc_new)
            evid_added += self._record_evidence(company, loc, p)
            self._merge_company_fields(company, p)
            if p.excluded:
                self.excluded_seen.setdefault(company.id, (p.exclusion_reason or "Excluded", p.exclusion_category or "excluded"))
            else:
                self.active_seen.add(company.id)
        self._apply_classification(company, members)
        company.last_run_id = self.run_id
        self.refresh_derived(company)
        if created and company.id in self.preexisting:
            created = False
        return company, created, locs_added, evid_added

    def _apply_classification(self, company: Company, members: list[Prepared]) -> None:
        """Store each record's verdict, then derive the industry from all of them (order-independent)."""
        for m in members:
            cls = m.classification
            if m.excluded:
                value, reason = verdicts.EXCLUDED + (m.exclusion_category or "excluded"), m.exclusion_reason or "Excluded"
            else:
                value, reason = cls.industry, cls.reason
            verdicts.upsert(self.session, company.id, source=m.raw.source, url=m.raw.source_url, value=value,
                            confidence="low" if cls.conflict else cls.confidence, reason=reason, now=self.now)
        verdicts.apply_industry(self.session, company, self.cfg)
        best = max(members, key=lambda m: (not m.excluded, m.classification.industry != "unknown", m.classification.relevance, m.raw.source))
        company.business_category = (best.classification.business_category or company.business_category or "")[:200] or None

    def _merge_company_fields(self, company: Company, p: Prepared) -> None:
        if company.website is None and p.website:
            company.website, company.domain = p.website, p.domain
        elif company.domain is None and p.domain:
            company.domain = p.domain
        if company.legal_name is None and p.raw.legal_name:
            company.legal_name = p.raw.legal_name[:200]
        if p.raw.employees is not None and normalise_scope(p.raw.employees_scope) in ("global", "unspecified"):
            if company.company_wide_employee_count is None:
                company.company_wide_employee_count = p.raw.employees
                company.employee_info = (p.raw.employee_info or f"{p.raw.employees} employees (company-wide, {p.raw.source})")[:300]
        if company.city == UNKNOWN_CITY and p.city:
            company.city = p.city[:80]
        if company.postal_code is None and p.postcode:
            company.postal_code = p.postcode
        if company.street is None and p.street_display:
            company.street = p.street_display

    def refresh_derived(self, company: Company) -> None:
        """Recompute verification, discovery status, research status and pipeline stage from stored evidence."""
        refresh_company_status(self.session, company, self.cfg, self.icp_criteria)


def location_confidence(p: Prepared, street: str | None = None) -> tuple[str, str]:
    """How far the stored position of a site can be trusted, and why."""
    has_street = bool(street or p.street_display)
    precision = p.raw.coord_precision
    if not p.coord_ok:
        return "none", "No coordinates"
    if precision == "place":
        return "approximate", "Centre of the headquarters city (Wikidata): not the company's building"
    if precision == "item":
        return "approximate", "Wikidata item position: the building is not verified"
    if has_street:
        return "address_match", f"Coordinates and street address from {p.raw.source}"
    return "coordinates_only", "Coordinates available, address unverified"


CONFIDENCE_RANK = {"none": 0, "approximate": 1, "coordinates_only": 2, "address_match": 3, "confirmed": 4}
