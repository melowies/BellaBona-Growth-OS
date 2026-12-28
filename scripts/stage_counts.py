"""Record computed qualification stages next to stored stage and discovery status, per campaign. Read-only.

Usage: python scripts/stage_counts.py <database file> <output json>
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session, selectinload  # noqa: E402

from app.db.models import Campaign, Company  # noqa: E402
from app.modules.qualification.service import evaluate_company  # noqa: E402

path, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
if not path.is_file():
    sys.exit(f"No such database: {path}")
engine = create_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
report: dict = {"database": path.name, "campaigns": {}, "companies": {}}
with Session(engine, autoflush=False) as session:
    for campaign in session.scalars(select(Campaign).order_by(Campaign.id)):
        counts = {k: Counter() for k in ("discovery_status", "stored_stage", "computed_stage", "icp_gate", "reasons", "status_and_stage")}
        for company in session.scalars(
            select(Company).where(Company.campaign_id == campaign.id).options(selectinload(Company.locations))
        ):
            ev = evaluate_company(session, company, campaign)
            status = company.discovery_status or "manual"
            counts["discovery_status"][status] += 1
            counts["stored_stage"][company.pipeline_stage.value] += 1
            counts["computed_stage"][ev.stage.value] += 1
            counts["icp_gate"][ev.icp_gate] += 1
            counts["reasons"].update(ev.reasons or ("none",))
            counts["status_and_stage"][f"{status} / {ev.stage.value}"] += 1
            report["companies"][company.id] = [company.name, status, ev.stage.value, ev.icp_gate, list(ev.reasons)]
        report["campaigns"][campaign.city] = {k: dict(sorted(v.items())) for k, v in counts.items()}
out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(report["campaigns"], ensure_ascii=False, indent=1))
