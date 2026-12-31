"""Import evidence a person researched outside the application: each row with its source and quotation.

A row counts only when a person marks it as reviewed. Until then it is stored as "awaiting manual review" and decides
nothing; importing the same row again as reviewed confirms it. Who reviewed it is kept in `human_approvals`. The
application does not open the source, so the quotation is as good as the person who copied it.

A headcount worded as approximate ("rund 300", "über 150") keeps its wording: the range it leaves open and the method are
stored beside the quotation, the confidence is low unless the file says otherwise, and even a review makes it an estimate,
never a verified number. A file may name the field `employee_count` with a `scope` of `site` or `company`, and may call
the review column `manual_review`.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utc_now
from app.db.models import Company, HumanApproval, ResearchEvidence
from app.db.models.enums import ApprovalStatus, ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.discovery import headcount
from app.discovery.normalize import normalize_postcode
from app.modules.companies.service import add_evidence, confirm_evidence, evidence_fingerprint
from app.research.estimates import stated_range

COLUMNS = ("company_id", "company_name", "field", "value", "source_url", "quotation", "review", "reviewed_by")
FIELDS = {"address": "address", "site_employees": "employees:location", "company_employees": "employees:unspecified", "register_record": "register_record"}
OPTIONAL = ("scope", "confidence")
SCOPES = {"site": "site_employees", "company": "company_employees"}
AWAITING, REVIEWED = "pending", "reviewed"
IMPORTED = "[Imported]"  # marks an estimate that came from a file and not from a decision about a research fact
ENTITY = "research_evidence"  # human_approvals.entity_type; entity_id is the evidence


@dataclass(frozen=True)
class Row:
    line: int
    company_id: int | None
    field: str
    result: str  # imported | confirmed | already there | refused
    detail: str = ""


def _problem(row: dict[str, str], company: Company | None) -> str:
    if company is None:
        return "no company with this company_id"
    if row["company_name"] and row["company_name"].casefold() != company.name.casefold():
        return f"company_id belongs to {company.name}"
    if row["field"] == "employee_count":
        return "state the scope of the count: site or company"
    if row.get("confidence") and row["confidence"] not in {str(c.value) for c in ConfidenceLevel}:
        return "confidence must be low, medium or high"
    if row["field"] not in FIELDS:
        return f"field must be one of {', '.join(FIELDS)}"
    if urlsplit(row["source_url"]).scheme not in ("http", "https") or not urlsplit(row["source_url"]).netloc:
        return "source_url must be a web address"
    if not row["quotation"]:
        return "quotation is missing"
    if not row["value"]:
        return "value is missing"
    if row["field"].endswith("employees") and not row["value"].isdigit():
        return "value must be a whole number"
    if row["review"] not in (AWAITING, REVIEWED):
        return f"review must be {AWAITING} or {REVIEWED}"
    if row["review"] == REVIEWED and not row["reviewed_by"]:
        return "reviewed_by is missing"
    return ""


def _location(company: Company, value: str, quotation: str) -> int | None:
    """The only site, or the one whose postcode the quotation or value states."""
    if len(company.locations) == 1:
        return company.locations[0].id
    named = [p.id for p in company.locations if (code := normalize_postcode(p.postal_code)) and code in f"{value} {quotation}"]
    return named[0] if len(named) == 1 else None


def _store(session: Session, company: Company, row: dict[str, str], location: int | None, *, apply: bool) -> tuple[str, str]:
    reviewed = row["review"] == REVIEWED
    label = f"reviewed by {row['reviewed_by']}" if reviewed else "awaiting manual review"
    field = FIELDS[row["field"]]
    excerpt, confidence, approximate = row["quotation"], row.get("confidence") or "", False
    if row["field"].endswith("employees"):
        found = stated_range(int(row["value"]), row["quotation"])
        if approximate := found.wording is not None:
            excerpt = headcount.with_method(headcount.with_range(excerpt, found.low, found.high), "rounded_statement") + f" {IMPORTED}"
            confidence = confidence or "low"
    target = VerificationStatus.ESTIMATED if approximate else VerificationStatus.VERIFIED
    stored = session.scalar(select(ResearchEvidence).where(
        ResearchEvidence.company_id == company.id, ResearchEvidence.fingerprint == evidence_fingerprint(company.id, field, row["source_url"], excerpt)))
    if stored is not None:
        if stored.value_text != row["value"]:
            return "refused", f"the same quotation is stored with the value {stored.value_text}"
        if not reviewed or stored.extraction_method != ExtractionMethod.MANUAL or stored.verification_status == target:
            return "already there", stored.verification_status.value
    if not apply:
        return "would be confirmed" if stored is not None else "would be imported", label
    if stored is not None:
        evidence, result = stored, "confirmed"
        if approximate:
            evidence.verification_status = target
        else:
            confirm_evidence(session, evidence)
    else:
        result = "imported"
        evidence = add_evidence(
            session, company.id, field_name=field, source_url=row["source_url"], excerpt=excerpt, value_text=row["value"], location_id=location,
            verification_status=target if reviewed else VerificationStatus.UNKNOWN, extraction_method=ExtractionMethod.MANUAL,
            confidence_level=ConfidenceLevel(confidence) if confidence else None)
    if reviewed:
        session.add(HumanApproval(entity_type=ENTITY, entity_id=evidence.id, status=ApprovalStatus.APPROVED, reviewed_by=row["reviewed_by"][:120], decided_at=utc_now()))
    session.commit()
    return result, label

def import_evidence(session: Session, path: Path, *, apply: bool) -> list[Row]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        names = {("review" if n == "manual_review" else n) for n in reader.fieldnames or ()}
        if missing := set(COLUMNS) - names - {"reviewed_by"}:  # a file of waiting rows has nobody to name
            raise ValueError(f"missing columns: {', '.join(sorted(missing))}")
        rows = []
        for raw in reader:
            row = {("review" if k == "manual_review" else k): (v or "").strip() for k, v in raw.items() if k}
            row = {k: row.get(k, "") for k in (*COLUMNS, *OPTIONAL)}
            if row["field"] == "employee_count":
                row["field"] = SCOPES.get(row["scope"], row["field"])
            rows.append(row)
    out = []
    for line, row in enumerate(rows, start=2):
        number = int(row["company_id"]) if row["company_id"].isdigit() else None
        company = session.get(Company, number) if number else None
        problem = _problem(row, company)
        location = None if problem else _location(company, row["value"], row["quotation"])
        if not problem and row["field"] == "site_employees" and location is None:
            problem = "the site is not clear: state its postcode"
        if problem:
            out.append(Row(line, number, row["field"], "refused", problem))
            continue
        out.append(Row(line, number, row["field"], *_store(session, company, row, location, apply=apply)))
    return out
