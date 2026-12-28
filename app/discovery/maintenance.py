"""One-off, idempotent data-integrity maintenance for databases created before schema v4.

Never deletes companies. It (1) backfills the per-run company ledger, (2) relabels legacy employee evidence by
scope, (3) downgrades legacy location claims (a Wikidata headquarters *place* is not the company's building),
and (4) applies the current relevance, industry and headcount rules to the stored evidence
(see app.discovery.reclassify), then derives every status and pipeline stage again.

Run with:  python -m app.discovery.maintenance                  apply
           python -m app.discovery.maintenance --preview FILE   write every change to FILE, change nothing
"""

from __future__ import annotations

import json
import sys
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Company, CompanyLocation, ResearchEvidence
from app.db.models.discovery import DiscoveryRunCompany
from app.db.models.enums import ExtractionMethod, VerificationStatus
from app.discovery.employees import classify_scope


def backfill_ledger(session: Session) -> int:
    """Create ledger rows from first_run_id (inserted) and last_run_id (updated). Idempotent."""
    existing = {(r.run_id, r.company_id) for r in session.scalars(select(DiscoveryRunCompany))}
    added = 0
    rows = session.execute(select(Company.id, Company.first_run_id, Company.last_run_id).where(Company.first_run_id.is_not(None)))
    for cid, first, last in rows:
        if (first, cid) not in existing:
            session.add(DiscoveryRunCompany(run_id=first, company_id=cid, outcome="inserted"))
            existing.add((first, cid))
            added += 1
        if last and last != first and (last, cid) not in existing:
            session.add(DiscoveryRunCompany(run_id=last, company_id=cid, outcome="updated"))
            existing.add((last, cid))
            added += 1
    session.flush()
    return added


def relabel_employee_evidence(session: Session) -> int:
    """Legacy plain `employees` evidence becomes `employees:<scope>` (scope read from the stored excerpt)."""
    changed = 0
    for ev in session.scalars(select(ResearchEvidence).where(ResearchEvidence.field_name == "employees")):
        if ev.extraction_method == ExtractionMethod.WEBSITE_IMPRINT:
            scope = classify_scope(ev.excerpt or "")
        else:
            scope = "unspecified"  # register data (Wikidata): company-wide, geography not stated
        ev.field_name = f"employees:{scope}"
        changed += 1
    session.flush()
    return changed


def relabel_locations(session: Session) -> dict[str, int]:
    stats = {"approximate": 0, "address_match": 0, "coordinates_only": 0, "none": 0, "confirmed": 0, "hq_unflagged": 0}
    imprint_ok = {
        e.company_id for e in session.scalars(
            select(ResearchEvidence).where(
                ResearchEvidence.field_name == "address",
                ResearchEvidence.extraction_method == ExtractionMethod.WEBSITE_IMPRINT,
                ResearchEvidence.verification_status == VerificationStatus.VERIFIED,
            )
        )
    }
    companies = session.scalars(select(Company).where(Company.discovery_status.is_not(None)).options(selectinload(Company.locations)))
    for company in companies:
        has_real = any(l.street and l.latitude is not None for l in company.locations)
        for loc in company.locations:
            if loc.location_confidence and loc.location_confidence != "none":
                continue
            if loc.latitude is None:
                level, note = "none", "No coordinates"
            elif loc.source_key == "wikidata" and not loc.street:
                level = "approximate"
                note = "Wikidata position / headquarters city centre: not the company's building"
                if loc.is_headquarters:
                    loc.is_headquarters = False
                    stats["hq_unflagged"] += 1
            elif loc.street:
                level, note = "address_match", f"Coordinates and street address from {loc.source_key or 'source'}"
            else:
                level, note = "coordinates_only", "Coordinates available, address unverified"
            if (
                company.id in imprint_ok and loc.street and company.postal_code and loc.postal_code == company.postal_code
                and loc.latitude is not None
            ):
                level, note = "confirmed", "Imprint address matches this site's postcode"
            loc.location_confidence, loc.location_note = level, note
            stats[level] += 1
        _ = has_real
    session.flush()
    return stats


def rescope_website_counts(session: Session) -> int:
    """Apply the current scope rules to stored website headcounts and detach counts that are not one site's."""
    from app.discovery.employees import SCOPE_LABELS, field_name, scope_of_field
    from app.discovery.website import site_for_count

    changed = 0
    for ev in session.scalars(select(ResearchEvidence).where(ResearchEvidence.field_name.like("employees%"))):
        if not (ev.excerpt or "").startswith("Website text:"):
            continue
        old, new = scope_of_field(ev.field_name), classify_scope(ev.excerpt)
        company, count = session.get(Company, ev.company_id), int(ev.value_text)
        if old == "location":
            target = site_for_count(company, ev.excerpt) if new == "location" else None
            for loc in company.locations:
                if loc.location_employee_count == count and loc is not target:
                    loc.location_employee_count = None
                    changed += old == new
        if old == new:
            continue
        ev.field_name = field_name(new)
        company.employee_info = f"{count} employees ({SCOPE_LABELS[new].lower()}; stated on the company website)"
        if new in ("global", "unspecified") and company.company_wide_employee_count is None:
            company.company_wide_employee_count = count
        changed += 1
    session.flush()
    return changed


def withdraw_non_company_domains(session: Session, cfg) -> int:
    """Archive and directory hosts are not a company's own website. The evidence row is kept, relabelled."""
    blocked = tuple(cfg.non_company_domains)
    changed = 0
    for company in session.scalars(select(Company).where(Company.domain.is_not(None), Company.discovery_status.is_not(None))):
        if not any(company.domain == d or company.domain.endswith("." + d) for d in blocked):
            continue
        for ev in session.scalars(
            select(ResearchEvidence).where(ResearchEvidence.company_id == company.id, ResearchEvidence.field_name == "website")
        ):
            if ev.value_text == company.website:
                ev.field_name = "rejected_website"
        company.website = company.domain = None
        changed += 1
    session.flush()
    return changed


def clean_legal_names(session: Session) -> int:
    """Strip imprint sentence text from website-derived legal names. The stored excerpt keeps the original."""
    from app.discovery.website import clean_legal_name

    changed = 0
    rows = session.scalars(
        select(ResearchEvidence).where(
            ResearchEvidence.field_name == "legal_name", ResearchEvidence.extraction_method == ExtractionMethod.WEBSITE_IMPRINT
        )
    )
    for ev in rows:
        old, new = ev.value_text or "", clean_legal_name(ev.value_text or "")
        if new == old:
            continue
        company = session.get(Company, ev.company_id)
        if company.legal_name == old[:200]:
            company.legal_name = new
        if new:
            ev.value_text = new
        else:
            ev.field_name = "rejected_legal_name"
        changed += 1
    session.flush()
    return changed


def recompute_statuses(session: Session, cfg) -> dict[str, dict[str, int]]:
    """Re-evaluate discovery status and pipeline stage of every discovered company from its stored evidence."""
    from app.discovery.icp import criteria_lookup
    from app.discovery.status import refresh_company_status

    criteria = criteria_lookup(session, cfg)
    statuses: Counter[str] = Counter()
    stages: Counter[str] = Counter()
    for company in session.scalars(select(Company).where(Company.discovery_status.is_not(None)).options(selectinload(Company.locations))):
        refresh_company_status(session, company, cfg, criteria(company))
        statuses[company.discovery_status] += 1
        stages[company.pipeline_stage.value] += 1
    session.flush()
    return {"status": dict(statuses), "stage": dict(stages)}


_STATE = ("name", "campaign_id", "discovery_status", "exclusion_category", "industry", "industry_confidence",
          "company_wide_employee_count", "status_reason", "pipeline_stage")


def snapshot(session: Session) -> dict[int, dict]:
    """What a user sees of every discovered company: the basis of the change list."""
    columns = [getattr(Company, c) for c in ("id", *_STATE)]
    rows = session.execute(select(*columns).where(Company.discovery_status.is_not(None)))
    return {row[0]: {**dict(zip(_STATE, row[1:], strict=True)), "pipeline_stage": row[-1].value} for row in rows}


def changes(before: dict[int, dict], after: dict[int, dict]) -> list[dict]:
    """Every company whose visible state differs, with only the fields that changed."""
    out = []
    for cid, new in sorted(after.items()):
        old = before.get(cid, {})
        diff = {k: [old.get(k), new[k]] for k in _STATE if old.get(k) != new[k]}
        if diff:
            out.append({"id": cid, "name": new["name"], "campaign_id": new["campaign_id"], "changes": diff})
    return out


def run(session: Session, *, commit: bool = True) -> dict:
    """Apply every step. With commit=False the caller inspects the pending changes and rolls them back."""
    from app.discovery import reclassify

    before = snapshot(session)
    pages = reclassify.PageCache(session)
    result = {
        "ledger_rows_added": backfill_ledger(session),
        "employee_evidence_relabelled": relabel_employee_evidence(session),
        "locations": relabel_locations(session),
        "website_counts": reclassify.review_website_counts(session, pages),
        "website_counts_rescoped": rescope_website_counts(session),
        "legal_names_cleaned": clean_legal_names(session),
    }
    from app.discovery.config import load_discovery_config
    from app.settings import get_settings

    cfg = load_discovery_config(get_settings())
    result["non_company_domains_withdrawn"] = withdraw_non_company_domains(session, cfg)
    result["source_verdicts_changed"] = reclassify.reclassify_records(session, cfg, pages)
    result["website_metadata"] = reclassify.review_website_metadata(session, cfg, pages)
    reclassify.refresh_industries(session, cfg)
    result["statuses_after_recompute"] = recompute_statuses(session, cfg)
    session.flush()
    result["changes"] = changes(before, snapshot(session))
    if commit:
        session.commit()
    return result


def main(argv: list[str] | None = None) -> None:
    import argparse
    from pathlib import Path

    from app.db.migrations import run_migrations
    from app.db.session import create_db_engine, create_session_factory
    from app.settings import get_settings

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--preview", metavar="FILE", help="write the changes to FILE and roll everything back")
    parser.add_argument("--report", metavar="FILE", help="apply, and write the changes made to FILE")
    parser.add_argument("--database", metavar="URL", help="database URL (default: the configured one)")
    args = parser.parse_args(argv)
    engine = create_db_engine(args.database or get_settings().resolved_database_url())
    if not args.preview:
        run_migrations(engine)
    with create_session_factory(engine)() as session:
        result = run(session, commit=not args.preview)
        if args.preview:
            session.rollback()
    if args.preview or args.report:
        Path(args.preview or args.report).write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({**result, "changes": len(result["changes"])}, indent=2), file=sys.stdout)


if __name__ == "__main__":  # pragma: no cover
    main()
