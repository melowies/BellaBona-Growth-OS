"""Plain-language view of stored evidence: labels for stored codes, short texts and the state of each statement.

Only the wording changes. Text quoted from a website is never rewritten, and the full address of every source stays
available in the expanded view.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from app import i18n
from app.db.models import ResearchEvidence
from app.db.models.enums import CanteenStatus, DecisionMakerRelevance, ExtractionMethod, VerificationStatus
from app.discovery import headcount
from app.discovery.employees import is_employee_field
from app.discovery.service import SOURCE_LABELS
from app.discovery.verdicts import EXCLUDED, PREFIX as VERDICT
from app.modules.qualification import service as qualification

REJECTED, CHECK, LISTING = "rejected_", "check_", "discovery:"
WITHDRAWN = "withdrawn"

# Every stored evidence field, in reading order. Withdrawn statements ("rejected_...") use the label of their field.
FIELD_LABELS: dict[str, str] = {
    **{f"{LISTING}{key}": f"Listed in {label}" for key, label in SOURCE_LABELS.items() if key != "website"},
    "legal_name": "Legal name",
    "website": "Website",
    "website_check": "Website check",
    "address": "Street address",
    "coordinates": "Map position",
    "industry": "Industry",
    f"{VERDICT}website": "Classification from the website",
    **{f"{VERDICT}{key}": f"Classification from {label}" for key, label in SOURCE_LABELS.items() if key != "website"},
    "employees:location": "Employees at one site",
    "employees:regional": "Employees in the region",
    "employees:germany": "Employees in Germany",
    "employees:global": "Employees worldwide",
    "employees:unspecified": "Employees, area not stated",
    "employees": "Employees, area not stated",
    "employee_count": "Employees, area not stated",
    "canteen_status": "Canteen",
    "meals": "Lunch",
    "benefit": "Benefit",
    "work_type": "Way of working",
    "decision_maker": "Contact",
    "buying_signal": "Buying signal",
    "hiring": "Vacancy",
    "site_list": "Sites",
    "company_status": "Company status",
    # Imported public statements. The stored value is a small record, shown as its number or text.
    "sourced:site_employees": "Public statement: employees at the site",
    "sourced:company_employees": "Public statement: employees company-wide",
    "sourced:headquarters": "Public statement: employees at the headquarters",
    "sourced:listed_team": "Public statement: listed team members",
    "sourced:site_share": "Public statement: share working on site (%)",
    "sourced:one_site": "Public statement: a single site",
    "sourced:canteen": "Public statement: canteen",
    "sourced:decision_maker": "Public statement: contact",
    "sourced:signal": "Public statement: buying signal",
    "sourced:benefit": "Public statement: benefit",
}
_ORDER = {name: i for i, name in enumerate(FIELD_LABELS)}

METHOD_LABELS: dict[str, str] = {
    ExtractionMethod.MANUAL.value: "Entered by hand",
    ExtractionMethod.WEBSITE_IMPRINT.value: "Read from the company website",
    ExtractionMethod.WEBSITE_CAREERS.value: "Read from the careers page",
    ExtractionMethod.WEBSITE_PRESS.value: "Read from a press page",
    ExtractionMethod.REGISTER_PUBLIC.value: "Public register",
    ExtractionMethod.DIRECTORY_PUBLIC.value: "Public directory",
    ExtractionMethod.INBOUND_FORM.value: "Submitted by the company",
    ExtractionMethod.AI_EXTRACTION.value: "Extracted by AI",
    ExtractionMethod.SIMULATION.value: "Simulated",
}

# state -> (label, icon, what it means). Colour comes from the badge class of the same name.
STATES: dict[str, tuple[str, str, str]] = {
    VerificationStatus.VERIFIED.value: ("Verified", "circle-check", "Confirmed by the source itself."),
    VerificationStatus.ESTIMATED.value: ("Estimated", "circle-approx", "An estimate. Nobody has confirmed the number."),
    VerificationStatus.INFERRED.value: (
        "Inferred", "circle-minus", "Taken from a directory or derived by a rule, not confirmed."),
    VerificationStatus.UNKNOWN.value: ("Unverified", "circle-dashed", "Nothing confirms this yet."),
    VerificationStatus.SIMULATED.value: ("Simulated", "sparkles", "Test data, not real research."),
    WITHDRAWN: ("Withdrawn", "circle-slash", "Kept for the record, but no longer used."),
}

CANTEEN_LABELS: dict[str, str] = {
    CanteenStatus.IN_HOUSE.value: "In-house canteen",
    CanteenStatus.EXTERNAL_PROVIDER.value: "External provider",
    CanteenStatus.NONE.value: "No canteen",
}
RELEVANCE_LABELS: dict[str, str] = {
    DecisionMakerRelevance.PURCHASING_DECISION_MAKER.value: "Decides on purchasing",
    DecisionMakerRelevance.EXECUTIVE_NOT_VERIFIED_BUYER.value: "Executive, not verified as a buyer",
    DecisionMakerRelevance.INFLUENCER.value: "Influences the decision",
    DecisionMakerRelevance.OPERATIONAL_CONTACT.value: "Operational contact",
}
BUYER_GATE_LABELS = {qualification.GATE_MATCHED: "Recorded", qualification.GATE_NOT_MATCHED: "None recorded yet"}
INTEREST_GATE_LABELS = {qualification.GATE_CONFIRMED: "Confirmed", qualification.GATE_NONE: "None recorded yet"}
SIGNAL_LABELS: dict[str, str] = {"hiring_food_role": "Hiring for a food role", "fictional_signal": "Fictional signal"}
_CHECK_VALUES = {"reachable": "Website answers", "unreachable": "Website does not answer"}

# A stored location confidence -> the state it is shown with. Every other confidence is unverified.
LOCATION_STATES = {"confirmed": VerificationStatus.VERIFIED.value, "address_match": VerificationStatus.INFERRED.value}

_URL = re.compile(r"https?://[^\s'\"<>()\[\]]+")
_CODE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")
_TAG = re.compile(r"\b([a-z][a-z:]*)=(?=\w)")
_SOURCE_KEY = re.compile(r"^(overpass|wikidata)\b")
_QUOTED = ("Website text:", "Website metadata", "Official website", "Imprint ")
_NOT_USED = re.compile(r"\s*\[(?:Not used|Check needed): (.*)\]\s*$", re.DOTALL)
_METHOD = re.compile(r"\s*\[(?:Method: [a-z_]+|Range: \d+-\d+)\]")
SHORT_TEXT = 130


def plain(code: object) -> str:
    """Fallback for a code without a label of its own: "place_or_building" gives "Place or building"."""
    words = " ".join(re.sub(r"[_:\-]+", " ", str(code or "")).split())
    return words[:1].upper() + words[1:]


def field_label(name: str) -> str:
    known = name.removeprefix(REJECTED).removeprefix(CHECK)
    return FIELD_LABELS.get(known) or plain(known)


def method_label(name: str, field: str = "") -> str:
    # Classifications are stored with the method of a directory, although a rule derived them.
    return "Rule applied to this source" if field.startswith(VERDICT) else METHOD_LABELS.get(name) or plain(name)


def signal_label(name: str) -> str:
    return SIGNAL_LABELS.get(name) or plain(name)


def state_of(field: str, verification: str) -> str:
    if field.startswith(CHECK):
        return VerificationStatus.UNKNOWN.value  # not confirmed, and not used until a person has looked at it
    return WITHDRAWN if field.startswith(REJECTED) else str(verification)


def _host(url: str) -> str:
    return url.split("/")[2].removeprefix("www.")


def source_name(url: str) -> str:
    """How a source is called in a link: the two directories by name, every other source by its site."""
    if not url.startswith(("https://", "http://")):
        return url
    name = _host(url)
    return {"openstreetmap.org": "OpenStreetMap", "wikidata.org": "Wikidata"}.get(name, name)


def readable(text: str | None, full_urls: bool = False) -> str:
    """Stored evidence text without internal names and markers. Addresses are cut to their site unless `full_urls`."""
    text = _METHOD.sub("", _NOT_USED.sub("", text or ""))
    text = _SOURCE_KEY.sub(lambda m: SOURCE_LABELS[m.group(1)], text)
    quoted = text.startswith(_QUOTED)
    parts, end = [], 0
    for match in [*_URL.finditer(text), None]:
        words = text[end:match.start() if match else None]
        if not quoted:
            words = _TAG.sub(r"\1: ", _CODE.sub(lambda m: m.group().replace("_", " "), words))
        parts.append(words)
        if match:
            parts.append(match.group() if full_urls else _host(match.group()))
            end = match.end()
    return "".join(parts)


def withdrawn_reason(text: str | None) -> str | None:
    """Why a withdrawn statement is not used, when the stored text says so."""
    match = _NOT_USED.search(text or "")
    return match.group(1) if match else None


def shorten(text: str, limit: int = SHORT_TEXT) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.") + "\u2026"


def _value(field: str, value: str | None, industry_labels: dict[str, str]) -> str:
    value, known = (value or "").strip(), field.removeprefix(REJECTED).removeprefix(CHECK)
    if known.startswith(VERDICT) or known == "industry":
        if value.startswith(EXCLUDED):
            return f"Not a target: {plain(value.removeprefix(EXCLUDED)).lower()}"
        return "No industry found" if value == "unknown" else industry_labels.get(value) or plain(value)
    if known.startswith("sourced:"):
        return _sourced_value(value)
    if known == "website_check":
        return _CHECK_VALUES.get(value) or plain(value)
    if known == "canteen_status":
        return CANTEEN_LABELS.get(value) or plain(value)
    if (known.startswith("employees") or known == "employee_count") and value.isascii() and value.isdigit():
        return f"{int(value):,}"
    return re.sub(r",(?=\S)", ", ", value) if known == "coordinates" else value


def _sourced_value(value: str) -> str:
    """The number or text of an imported statement, with its detail. The record itself is never shown."""
    try:
        record = json.loads(value)
        parts = (str(record.get("value") or ""), str(record.get("detail") or ""))
    except (ValueError, AttributeError):
        return value
    return ", ".join(part for part in parts if part)


@dataclass(frozen=True)
class EvidenceRow:
    """One stored statement, ready to show."""

    id: int
    label: str
    value: str
    short: str
    text: str
    full: str
    url: str
    source: str
    method: str
    state: str
    confidence: str | None
    reason: str | None  # why a withdrawn statement is not used
    estimate: str | None  # how an estimate was made
    retrieved_at: datetime


def evidence_row(row: ResearchEvidence, industry_labels: dict[str, str]) -> EvidenceRow:
    state = state_of(row.field_name, row.verification_status.value)
    estimated = is_employee_field(row.field_name) and state == VerificationStatus.ESTIMATED.value
    method = headcount.estimation_method(row.excerpt, row.extraction_method) if estimated else None
    text = readable(row.excerpt)
    return EvidenceRow(
        id=row.id, label=field_label(row.field_name), value=_value(row.field_name, row.value_text, industry_labels),
        short=shorten(text), text=text, full=readable(row.excerpt, full_urls=True),
        url=row.source_url, source=source_name(row.source_url),
        method=method_label(row.extraction_method.value, row.field_name), state=state,
        confidence=row.confidence_level.value if row.confidence_level else None,
        reason=withdrawn_reason(row.excerpt), estimate=headcount.ESTIMATION_METHODS[method][1] if method else None,
        retrieved_at=row.retrieved_at,
    )


def evidence_rows(rows: Iterable[ResearchEvidence], industry_labels: dict[str, str]) -> list[EvidenceRow]:
    """All statements in reading order: by field, withdrawn ones last, oldest first."""
    ordered = sorted(rows, key=lambda r: (
        r.field_name.startswith((REJECTED, CHECK)), _ORDER.get(r.field_name.removeprefix(REJECTED).removeprefix(CHECK), len(_ORDER)), r.id))
    return [evidence_row(r, industry_labels) for r in ordered]


GROUP_FROM = 3  # fewer records of one kind are easier to read one by one, unless they say the same
SHOWN_VALUES = 3


@dataclass(frozen=True)
class EvidenceGroup:
    """Records of one kind and one state, shown as one line. It holds every record; nothing is merged or dropped."""

    label: str
    state: str
    rows: tuple[EvidenceRow, ...]

    @property
    def values(self) -> list[str]:
        """The different values, in reading order."""
        found: dict[str, str] = {}
        for row in self.rows:
            if row.value:
                found.setdefault(_same(row.value), _bare(row.value))
        return list(found.values())

    @property
    def sources(self) -> list[tuple[str, int]]:
        return Counter(r.source for r in self.rows).most_common()

    @property
    def confidences(self) -> list[str]:
        return [c for c in ("high", "medium", "low") if any(r.confidence == c for r in self.rows)]

    @property
    def summary(self) -> str:
        """What the records say together, without hiding that they differ."""
        values = self.values
        if not values:
            return "No separate values"
        if len(values) == 1:
            return i18n._("All {n} say: {value}", n=len(self.rows), value=shorten(values[0]))
        more = len(values) - SHOWN_VALUES
        return "; ".join(shorten(v, 60) for v in values[:SHOWN_VALUES]) + (f" and {more} more" if more > 0 else "")


def _bare(value: str) -> str:
    """A web address without the parts that do not make it a different one; any other value as it is."""
    return re.sub(r"^https?://(www\.)?", "", value).rstrip("/") if value.startswith(("http://", "https://")) else value


def _same(value: str) -> str:
    return _bare(value).casefold()


def evidence_groups(rows: Iterable[EvidenceRow]) -> list[EvidenceGroup]:
    """Repeated records together, single ones as groups of one. The order is that of each group's first record."""
    kinds: dict[tuple[str, str], list[EvidenceRow]] = {}
    for row in rows:
        kinds.setdefault((row.label, row.state), []).append(row)
    out = []
    for (label, state), found in kinds.items():
        repeated = len(found) >= GROUP_FROM or (len(found) > 1 and len({_same(r.value) for r in found}) == 1)
        out += [EvidenceGroup(label, state, tuple(found))] if repeated else [EvidenceGroup(label, state, (r,)) for r in found]
    return out


def state_counts(rows: Iterable[EvidenceRow]) -> list[tuple[str, int]]:
    """("verified", 3), ... in the order of STATES, without the states that do not occur."""
    counts = Counter(r.state for r in rows)
    return [(state, counts[state]) for state in STATES if counts[state]]


TEMPLATE_GLOBALS = {
    "STATES": STATES, "CANTEEN_LABELS": CANTEEN_LABELS, "RELEVANCE_LABELS": RELEVANCE_LABELS,
    "LOCATION_STATES": LOCATION_STATES, "BUYER_GATE_LABELS": BUYER_GATE_LABELS, "INTEREST_GATE_LABELS": INTEREST_GATE_LABELS,
    "source_name": source_name, "state_of": state_of, "withdrawn_reason": withdrawn_reason,
}
TEMPLATE_FILTERS = {"field_label": field_label, "signal_label": signal_label, "readable": readable, "plain": plain}
