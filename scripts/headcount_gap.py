"""Companies that lack only a site headcount, per campaign and town, with the reason. Read-only.

"Only a site headcount" means: active, nothing contradicts a fit, and industry, location and identity are confirmed.
The town is that of the site shown in the tables. Every stored site headcount is listed separately with its quality.

Usage: python scripts/headcount_gap.py [database file] [--json FILE]
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session, selectinload  # noqa: E402

from app.db.models import Campaign, Company, ResearchEvidence  # noqa: E402
from app.discovery import icp  # noqa: E402
from app.discovery.service import site_address  # noqa: E402
from app.modules.qualification.service import REASON_LABELS  # noqa: E402

# Everything the evaluation reads. The other rows (coordinates, web pages, withdrawn statements) do not matter to it.
FIELDS = ResearchEvidence.field_name


def report(session: Session) -> dict:
    out: dict = {"campaigns": {}, "site_headcounts": []}
    criteria = icp.criteria_lookup(session)
    evidence = defaultdict(list)
    for row in session.scalars(select(ResearchEvidence).where(
        FIELDS.like("employees%") | FIELDS.like("discovery:%") | (FIELDS == "address")
    )):
        evidence[row.company_id].append(row)
    for campaign in session.scalars(select(Campaign).order_by(Campaign.id)):
        reasons: Counter = Counter()
        towns: dict[str, Counter] = defaultdict(Counter)
        listed = []
        for company in session.scalars(select(Company).where(Company.campaign_id == campaign.id, Company.discovery_status.is_not(None))
                                       .options(selectinload(Company.locations))):
            result = icp.evaluate(company, evidence[company.id], criteria(company))
            for count in result.site_counts:
                out["site_headcounts"].append({"campaign": campaign.city, "company_id": company.id, "company": company.name,
                                               "status": company.discovery_status, **count.as_dict()})
            if company.discovery_status == "excluded" or result.negative or set(result.incomplete) != {icp.HEADCOUNT}:
                continue
            reason = REASON_LABELS[result.incomplete[icp.HEADCOUNT][0]]
            town = site_address(company)["city"] or "not recorded"
            reasons[reason] += 1
            towns[town][reason] += 1
            listed.append({"id": company.id, "name": company.name, "town": town, "industry": company.industry, "reason": reason})
        out["campaigns"][campaign.city] = {
            "total": len(listed), "reasons": dict(reasons.most_common()),
            "towns": {t: dict(c) for t, c in sorted(towns.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))},
            "companies": sorted(listed, key=lambda c: (c["town"], c["name"].lower())),
        }
    out["site_headcount_quality"] = dict(Counter(c["quality"] for c in out["site_headcounts"]))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("database", nargs="?", default="data/growth_os.db")
    parser.add_argument("--json", metavar="FILE", help="also write the full list, company by company")
    args = parser.parse_args()
    path = Path(args.database).resolve()
    if not path.is_file():
        sys.exit(f"No such database: {path}")
    engine = create_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    with Session(engine, autoflush=False) as session:
        result = report(session)
    engine.dispose()
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    for city, data in result["campaigns"].items():
        print(f"\n{city}: {data['total']} companies lack only a site headcount")
        for reason, n in data["reasons"].items():
            print(f"  {n:4}  {reason}")
        for town, reasons in data["towns"].items():
            print(f"    {sum(reasons.values()):4}  {town}" + (f"  ({'; '.join(f'{n} {r}' for r, n in reasons.items())})" if len(reasons) > 1 else ""))
    print("\nStored site headcounts by quality:", result["site_headcount_quality"] or "none")
    for c in result["site_headcounts"]:
        print(f"  {c['company']} ({c['campaign']}, {c['status']}): {c['count']}, {c['quality_label']}; {c['source_url']}")


if __name__ == "__main__":
    main()
