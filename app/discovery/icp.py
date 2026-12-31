"""The one evidence-based ICP evaluation. Discovery status and pipeline stage both read it; neither reads the other.

Each criterion (industry, location, headcount, identity) ends in one of three states:

  confirmed   evidence supports it
  incomplete  nothing found yet, or too weak or contradictory to decide. Never a rejection.
  negative    evidence contradicts it

This module only reads stored evidence. It must not import the pipeline, the status rules or the qualification
service, all of which import it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Campaign, Company, CompanyLocation, ResearchEvidence
from app.db.models.discovery import DiscoveryRun
from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.classify import is_venue_industry
from app.discovery.config import DiscoveryConfig, load_discovery_config
from app.discovery.employees import SCOPES, is_employee_field, scope_of_field
from app.discovery import headcount
from app.discovery.geo import distance_from_center, is_reliable_coordinate
from app.discovery.normalize import legal_form, normalize_city

INDUSTRY, LOCATION, HEADCOUNT, IDENTITY = "industry", "location", "headcount", "identity"
CRITERION_LABELS = {INDUSTRY: "Industry", LOCATION: "Location", HEADCOUNT: "Site headcount", IDENTITY: "Identity"}

REASON_EMPLOYEE_COUNT_UNKNOWN = "employee_count_unknown"
REASON_INDUSTRY_NOT_TARGETED = "industry_not_targeted"
REASON_INDUSTRY_UNKNOWN = "industry_unknown"
REASON_INDUSTRY_UNCONFIRMED = "industry_unconfirmed"
REASON_INDUSTRY_WEAK = "industry_weak_evidence"
REASON_INDUSTRY_CONFLICT = "industry_conflict"
REASON_OUTSIDE_RADIUS = "outside_radius"
REASON_LOCATION_UNVERIFIED = "location_unverified"
REASON_SITE_ADDRESS_UNVERIFIED = "site_address_unverified"
REASON_ONSITE_HEADCOUNT_UNVERIFIED = "onsite_headcount_unverified"
REASON_HEADCOUNT_CONFLICT = "headcount_conflict"
REASON_ESTIMATE_UNSUPPORTED = "site_estimate_unsupported"
REASON_IDENTITY_UNCONFIRMED = "identity_unconfirmed"
REASON_EMPLOYEE_COUNT_BELOW_MINIMUM = "employee_count_below_minimum"

GEO_INSIDE, GEO_OUTSIDE, GEO_UNVERIFIED = "inside", "outside", "unverified"
VERIFIED_LOCATION = frozenset({"confirmed", "address_match"})
# A headcount that nobody has checked, or that was only inferred, is too weak to decide anything.
_USABLE_COUNT = frozenset({VerificationStatus.VERIFIED, VerificationStatus.ESTIMATED})
_OWN_RESEARCH = frozenset({ExtractionMethod.WEBSITE_IMPRINT, ExtractionMethod.MANUAL})
_CONFLICT_RATIO = 3


@dataclass(frozen=True)
class IcpCriteria:
    """What a company of one campaign must fulfil."""

    min_employees: int
    radius_km: float
    city: str
    targets: frozenset[str]
    center: tuple[float, float] | None = None
    # Set by the discovery run that last saw the company. Its stricter minimum and its industry selection apply to discovered companies.
    selected: frozenset[str] | None = None
    run_min_employees: int = 0
    corporate_forms: frozenset[str] = frozenset()

    @property
    def discovery_minimum(self) -> int:
        return max(self.min_employees, self.run_min_employees)


@dataclass(frozen=True)
class IcpEvaluation:
    confirmed: tuple[str, ...]
    incomplete: dict[str, tuple[str, ...]]  # criterion -> reason codes
    negative: dict[str, tuple[str, ...]]
    employee_count: int | None = None
    site_employee_count: int | None = None
    # Every site headcount with its quality (verified, estimated, incomplete, unchecked), and the one that is used.
    site_counts: tuple[headcount.SiteCount, ...] = ()
    used_site_count: headcount.SiteCount | None = None
    # Every usable published count by scope, and the smallest one that limits the size of any single site.
    counts: dict[str, list[int]] = field(default_factory=dict)
    upper_bound: tuple[str, int] | None = None
    count_conflict: str | None = None
    geography: str = GEO_UNVERIFIED
    identity_confirmed: bool = False
    corporate_venue: bool = False
    has_research: bool = False

    @property
    def matched(self) -> bool:
        return not self.incomplete and not self.negative

    @property
    def incomplete_reasons(self) -> tuple[str, ...]:
        return tuple(r for reasons in self.incomplete.values() for r in reasons)

    @property
    def negative_reasons(self) -> tuple[str, ...]:
        return tuple(r for reasons in self.negative.values() for r in reasons)


# ------------------------------------------------------------------ criteria of a campaign
def campaign_criteria(
    session: Session, campaign: Campaign, cfg: DiscoveryConfig | None = None, *, run_id: int | None = None,
) -> IcpCriteria:
    """Criteria of the campaign together with those of one run (default: the latest)."""
    cfg = cfg or load_discovery_config()
    runs = session.execute(
        select(DiscoveryRun.criteria, DiscoveryRun.center_lat, DiscoveryRun.center_lon, DiscoveryRun.id)
        .where(DiscoveryRun.campaign_id == campaign.id).order_by(DiscoveryRun.id.desc())
    ).all()
    city = (campaign.config_snapshot or {}).get("city")
    center = None
    if isinstance(city, dict) and is_reliable_coordinate(city.get("latitude"), city.get("longitude")):
        center = (float(city["latitude"]), float(city["longitude"]))
    else:
        center = next(((r[1], r[2]) for r in runs if r[1] is not None and r[2] is not None), None)
    run = next((r for r in runs if r[3] == run_id), runs[0] if runs else None)
    searched = (run[0] or {}) if run else {}
    return IcpCriteria(
        min_employees=campaign.min_employees, radius_km=campaign.radius_km, city=campaign.city, center=center,
        targets=frozenset(str(i).strip().lower() for i in (campaign.target_industries or [])),
        selected=frozenset(cfg.industries_for_groups(searched.get("industries"))) if run else None,
        run_min_employees=int(searched.get("min_employees") or 0),
        corporate_forms=frozenset(cfg.corporate_forms),
    )


def criteria_lookup(session: Session, cfg: DiscoveryConfig | None = None) -> Callable[[Company], IcpCriteria]:
    """The criteria each company is judged by, read once per campaign and run.

    A company is judged by the search that last saw it: a later search for something else must not re-judge it.
    """
    known: dict[tuple[int, int | None], IcpCriteria] = {}

    def of(company: Company) -> IcpCriteria:
        key = (company.campaign_id, company.last_run_id)
        if key not in known:
            known[key] = campaign_criteria(session, company.campaign, cfg, run_id=company.last_run_id)
        return known[key]

    return of


# ------------------------------------------------------------------ single criteria
def site_confidence(location: CompanyLocation) -> str:
    """How far a site's position can be trusted. A site entered by hand is judged by what was entered."""
    if location.location_confidence:
        return location.location_confidence
    if not is_reliable_coordinate(location.latitude, location.longitude):
        return "none"
    return "address_match" if location.street else "coordinates_only"


def _geography(company: Company, criteria: IcpCriteria) -> tuple[str, list[CompanyLocation]]:
    """Geography result and the sites proven to be inside the radius.

    Site coordinates decide. The municipality name is only used when no site has a usable position, and can then
    only support a company, never rule it out.
    """
    distances: list[tuple[CompanyLocation, float]] = []
    for location in company.locations:
        # A city centre or an unverified item position is not a position of the site.
        if (not is_reliable_coordinate(location.latitude, location.longitude)
                or location.coordinate_quality == "place" or site_confidence(location) in ("approximate", "none")):
            continue
        distance = (distance_from_center(location.latitude, location.longitude, *criteria.center)
                    if criteria.center else location.distance_km)
        if distance is not None:
            distances.append((location, distance))
    inside = [location for location, distance in distances if distance <= criteria.radius_km]
    if inside:
        return GEO_INSIDE, inside
    if distances:
        return GEO_OUTSIDE, []
    city = normalize_city(company.city)
    if city and city == normalize_city(criteria.city):
        return GEO_INSIDE, []
    return GEO_UNVERIFIED, []


def is_corporate_venue(company: Company, criteria: IcpCriteria) -> bool:
    """A hospitality or retail operator recorded as a company: possibly its office, so never ruled out by industry."""
    return is_venue_industry(company.industry or "") and (
        legal_form(company.name, set(criteria.corporate_forms)) is not None or company.discovery_source == "wikidata")


def _industry(company: Company, criteria: IcpCriteria) -> tuple[str | None, bool]:
    """(reason, is negative) for a discovered company. (None, False) when confirmed."""
    industry = (company.industry or "").strip().lower()
    if (company.industry_reason or "").startswith("Conflicting evidence"):
        return REASON_INDUSTRY_CONFLICT, False
    if industry in ("", "unknown"):
        return REASON_INDUSTRY_UNKNOWN, False
    certain = company.industry_confidence in ("medium", "high")
    selected = criteria.targets if criteria.selected is None else criteria.selected
    if industry not in selected:
        negative = certain and not is_corporate_venue(company, criteria)
        return (REASON_INDUSTRY_NOT_TARGETED if negative else REASON_INDUSTRY_UNCONFIRMED), negative
    if industry not in criteria.targets:
        return REASON_INDUSTRY_UNCONFIRMED, False
    return (None if certain else REASON_INDUSTRY_WEAK), False


def _count_of(row: ResearchEvidence) -> int | None:
    if is_employee_field(row.field_name) and (row.value_text or "").isdigit() and row.verification_status in _USABLE_COUNT:
        return int(row.value_text)
    return None


def _counts_conflict(counts: dict[str, list[int]], sites: dict[int, set[int]]) -> str | None:
    # Different sites may differ in size: location counts are only compared with each other for one site.
    groups = [(s, v) for s, v in counts.items() if s != "location"] + [("location", list(v)) for v in sites.values()]
    for scope, values in groups:
        if len(values) >= 2 and min(values) > 0 and max(values) / min(values) >= _CONFLICT_RATIO:
            return f"{scope} employee counts disagree ({min(values)} vs {max(values)})"
    order = ["location", "regional", "germany", "global"]
    for i, small in enumerate(order):
        for large in order[i + 1:]:
            if counts[small] and counts[large] and max(counts[small]) > max(counts[large]):
                return f"{small} count ({max(counts[small])}) exceeds {large} count ({max(counts[large])})"
    return None


# ------------------------------------------------------------------ the evaluation
def evaluate(company: Company, evidence: Iterable[ResearchEvidence], criteria: IcpCriteria) -> IcpEvaluation:
    """Judge one company from its stored evidence. A pure function: reads no status and no stage."""
    evidence = [e for e in evidence if e.verification_status != VerificationStatus.SIMULATED
                and e.extraction_method != ExtractionMethod.SIMULATION]
    if company.discovery_status is None:
        return _evaluate_manual(company, evidence, criteria)

    minimum = criteria.discovery_minimum
    incomplete: dict[str, tuple[str, ...]] = {}
    negative: dict[str, tuple[str, ...]] = {}

    industry_reason, industry_negative = _industry(company, criteria)
    if industry_reason:
        (negative if industry_negative else incomplete)[INDUSTRY] = (industry_reason,)

    geography, inside = _geography(company, criteria)
    if geography == GEO_OUTSIDE:
        negative[LOCATION] = (REASON_OUTSIDE_RADIUS,)
    elif geography == GEO_UNVERIFIED:
        incomplete[LOCATION] = (REASON_LOCATION_UNVERIFIED,)
    elif not any(site_confidence(loc) in VERIFIED_LOCATION for loc in inside):
        incomplete[LOCATION] = (REASON_SITE_ADDRESS_UNVERIFIED,)

    # Headcounts, by scope and by site. Scopes are never merged.
    counts: dict[str, list[int]] = {scope: [] for scope in SCOPES}
    sites: dict[int, set[int]] = {}
    published = headcount.site_counts(company, evidence)
    # An estimate without evidence, method or confidence is incomplete: it neither confirms nor rules out anything.
    weak_count = any(not c.usable for c in published)
    unsupported = any(c.quality == headcount.INCOMPLETE for c in published)
    for found in published:
        if found.usable:
            counts["location"].append(found.count)
            if found.location_id is not None:
                sites.setdefault(found.location_id, set()).add(found.count)
    for row in evidence:
        if headcount.is_site_count(row):
            continue
        count = _count_of(row)
        if count is None:
            weak_count |= is_employee_field(row.field_name) and (row.value_text or "").isdigit()
            continue
        counts[scope_of_field(row.field_name)].append(count)
    wide = company.company_wide_employee_count
    if wide is not None and not any(wide in counts[s] for s in SCOPES if s != "location"):
        counts["unspecified"].append(wide)

    # A count of the whole company, the country or the region is an upper bound for each of its sites.
    bounds = [(s, min(v)) for s, v in counts.items() if s != "location" and v]
    upper_bound = min(bounds, key=lambda b: b[1]) if bounds else None
    verified_inside = [loc for loc in inside if site_confidence(loc) in VERIFIED_LOCATION]
    large_enough = [loc for loc in verified_inside if max(sites.get(loc.id, {0})) >= minimum]
    clear = [loc for loc in large_enough if min(sites[loc.id]) >= minimum]
    known_inside = [max(sites[loc.id]) for loc in inside if loc.id in sites]
    onsite = max(known_inside) if known_inside else None
    inside_ids = {loc.id for loc in inside}
    used = next((c for c in published if c.usable and c.count == onsite and c.location_id in inside_ids), None)
    conflict = _counts_conflict(counts, sites)
    if large_enough:
        if not clear or conflict or (upper_bound and upper_bound[1] < minimum):
            conflict = conflict or "published employee counts disagree about the minimum"
            incomplete[HEADCOUNT] = (REASON_HEADCOUNT_CONFLICT,)
    elif upper_bound and upper_bound[1] < minimum:
        negative[HEADCOUNT] = (REASON_EMPLOYEE_COUNT_BELOW_MINIMUM,)
    elif inside and len(known_inside) == len(inside) and onsite < minimum:
        negative[HEADCOUNT] = (REASON_EMPLOYEE_COUNT_BELOW_MINIMUM,)
    elif conflict:
        incomplete[HEADCOUNT] = (REASON_HEADCOUNT_CONFLICT,)
    elif unsupported and not counts["location"]:
        incomplete[HEADCOUNT] = (REASON_ESTIMATE_UNSUPPORTED,)
    elif weak_count or any(counts.values()):
        incomplete[HEADCOUNT] = (REASON_ONSITE_HEADCOUNT_UNVERIFIED,)
    else:
        incomplete[HEADCOUNT] = (REASON_EMPLOYEE_COUNT_UNKNOWN,)

    sources = {e.field_name for e in evidence if e.field_name.startswith("discovery:")}
    identity = len(sources) >= 2 or any(
        e.field_name == "address" and e.extraction_method in _OWN_RESEARCH
        and e.verification_status == VerificationStatus.VERIFIED for e in evidence)
    if not identity:
        incomplete[IDENTITY] = (REASON_IDENTITY_UNCONFIRMED,)

    return IcpEvaluation(
        confirmed=tuple(c for c in CRITERION_LABELS if c not in incomplete and c not in negative),
        incomplete=incomplete, negative=negative,
        employee_count=onsite if onsite is not None else wide, site_employee_count=onsite,
        site_counts=tuple(published), used_site_count=used,
        counts=counts, upper_bound=upper_bound, count_conflict=conflict, geography=geography,
        identity_confirmed=identity, corporate_venue=is_corporate_venue(company, criteria),
        has_research=any(_is_research(e) for e in evidence),
    )


def _is_research(row: ResearchEvidence) -> bool:
    """A fact found on the company's own website or entered by hand: more than being listed in a directory.

    That a website answered is not a fact about the company, and a withdrawn statement is no longer one.
    """
    return row.extraction_method in _OWN_RESEARCH and row.field_name != "website_check" and not row.field_name.startswith(
        ("rejected_", "check_", "verdict:", "discovery:"))


def _evaluate_manual(company: Company, evidence: list[ResearchEvidence], criteria: IcpCriteria) -> IcpEvaluation:
    """Companies entered by hand: identity is given, and a company-wide headcount is accepted.

    A site headcount needs the same support as anywhere else: without it the number is shown but decides nothing."""
    incomplete: dict[str, tuple[str, ...]] = {}
    negative: dict[str, tuple[str, ...]] = {}
    industry = (company.industry or "").strip().lower()
    if industry in ("", "unknown"):
        incomplete[INDUSTRY] = (REASON_INDUSTRY_UNKNOWN,)
    elif industry not in criteria.targets:
        negative[INDUSTRY] = (REASON_INDUSTRY_NOT_TARGETED,)
    geography, _ = _geography(company, criteria)
    if geography == GEO_OUTSIDE:
        negative[LOCATION] = (REASON_OUTSIDE_RADIUS,)
    elif geography == GEO_UNVERIFIED:
        incomplete[LOCATION] = (REASON_LOCATION_UNVERIFIED,)
    published = headcount.site_counts(company, evidence)
    count = company.company_wide_employee_count
    used = None
    if count is None:
        used = max((c for c in published if c.usable and c.location_id is not None), key=lambda c: c.count, default=None)
        count = used.count if used else None
    if count is None:
        unsupported = any(c.quality == headcount.INCOMPLETE for c in published)
        incomplete[HEADCOUNT] = (REASON_ESTIMATE_UNSUPPORTED if unsupported else
                                 REASON_ONSITE_HEADCOUNT_UNVERIFIED if published else REASON_EMPLOYEE_COUNT_UNKNOWN,)
    elif count < criteria.min_employees:
        negative[HEADCOUNT] = (REASON_EMPLOYEE_COUNT_BELOW_MINIMUM,)
    return IcpEvaluation(
        confirmed=tuple(c for c in CRITERION_LABELS if c not in incomplete and c not in negative),
        incomplete=incomplete, negative=negative, employee_count=count, geography=geography,
        site_counts=tuple(published), used_site_count=used,
        identity_confirmed=True, has_research=bool(evidence),
    )


def evidence_of(session: Session, company_id: int) -> list[ResearchEvidence]:
    session.flush()  # sessions here run with autoflush off: evidence added a moment ago must be visible
    return list(session.scalars(select(ResearchEvidence).where(ResearchEvidence.company_id == company_id)))


def evaluate_stored(session: Session, company: Company, criteria: IcpCriteria) -> IcpEvaluation:
    return evaluate(company, evidence_of(session, company.id), criteria)
