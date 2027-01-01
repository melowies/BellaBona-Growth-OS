"""Companies page: the table state in the URL, and the rows for it from the shared discovery row service."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config_loader import AppConfig
from app.db.models import Campaign, Company, ResearchEvidence
from app.db.models.enums import PipelineStage, VerificationStatus
from app.discovery import service
from app.modules.dashboard.view import STAGE_LABELS

PAGE_SIZES = (25, 50, 100)
SORT_KEYS = ("fit", "name", "industry", "city", "distance", "employees", "completeness", "stage")
_DESC_FIRST = {"fit", "employees", "completeness"}
VERIFICATION_LABELS = {"verified": "Identity verified", "inferred": "Single source", "unknown": "Unverified"}
COMPLETENESS_LABELS = {
    "high": "Complete, 75% and up", "medium": "Partial, 50 to 74%", "low": "Sparse, under 50%",
    "missing_employees": "No employee count", "missing_website": "No website",
    "missing_address": "No street address", "no_coordinates": "No coordinates",
}
# Entry points from the Overview; shown as a removable chip.
EVIDENCE_FILTERS = {"missing_evidence": "Missing research evidence", "needs_verification": "Requires verification"}

LOGO_DIR = Path(__file__).resolve().parent / "static" / "img" / "logos"
_DOMAIN = re.compile(r"[a-z0-9][a-z0-9.-]*")
_WORD = re.compile(r"[^\W_]+")
_LEGAL_FORMS = {"gmbh", "ag", "kg", "eg", "gbr", "ohg", "ug", "se", "mbh", "mbb", "partg", "co", "ev", "e", "v",
                "und", "der", "die", "das", "an", "für"}


@dataclass(frozen=True)
class ListState:
    """Everything that decides which rows are shown, in the order it appears in the URL."""

    q: str = ""
    industry: str = ""
    verification: str = ""
    completeness: str = ""
    stage: str = ""
    filter: str = ""
    excluded: bool = False
    sort: str = "fit"
    dir: str = "desc"
    size: int = PAGE_SIZES[0]
    page: int = 1

    @classmethod
    def parse(cls, params: Mapping[str, str]) -> ListState:
        """Read a query string. Unknown or malformed values fall back to the default instead of failing."""
        def one_of(key: str, allowed: Any, default: str = "") -> str:
            value = params.get(key, "")
            return value if value in allowed else default

        def number(key: str, default: int) -> int:
            value = params.get(key, "")
            return int(value) if value.isascii() and value.isdigit() and len(value) < 7 else default

        industry = params.get("industry", "")
        size = number("size", cls.size)
        return cls(
            q=params.get("q", "").strip()[:200],
            industry=industry if re.fullmatch(r"[a-z0-9_]{1,60}", industry) else "",
            verification=one_of("verification", VERIFICATION_LABELS),
            completeness=one_of("completeness", COMPLETENESS_LABELS),
            stage=one_of("stage", {s.value for s in PipelineStage}),
            filter=one_of("filter", EVIDENCE_FILTERS),
            excluded=params.get("excluded", "").lower() in {"true", "1"},
            sort=one_of("sort", SORT_KEYS, cls.sort),
            dir=one_of("dir", ("asc", "desc"), cls.dir),
            size=size if size in PAGE_SIZES else cls.size,
            page=max(1, number("page", 1)),
        )

    @classmethod
    def from_query(cls, query: str) -> ListState:
        return cls.parse(dict(parse_qsl(query[:2000])))

    @property
    def query(self) -> str:
        """The canonical query string: only what differs from the default."""
        return urlencode([(k, "true" if v is True else v) for k, v in asdict(self).items() if v != getattr(ListState, k)])

    def url(self, **changes: Any) -> str:
        """Link to this list with some values changed. Any change starts again at page 1 unless a page is given."""
        query = replace(self, **{"page": 1, **changes}).query
        return "/companies" + (f"?{query}" if query else "")

    @property
    def here(self) -> str:
        return self.url(page=self.page)

    def sort_url(self, key: str) -> str:
        if key == self.sort:
            return self.url(dir="desc" if self.dir == "asc" else "asc")
        return self.url(sort=key, dir="desc" if key in _DESC_FIRST else "asc")

    def company_url(self, company_id: int) -> str:
        """Link to a company that carries this list along, so its back link can restore it."""
        return f"/companies/{company_id}" + (f"?back={quote(self.query, safe='')}" if self.query else "")


def _count(session: Session, *where: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(Company).where(*where)) or 0)


def list_companies(
    session: Session, config: AppConfig, campaign: Campaign | None, state: ListState, research: Mapping[int, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """One page of companies for the state, plus the totals and options the toolbar needs."""
    if campaign is None:
        return {"rows": [], "total": 0, "pages": 1, "all_total": 0, "excluded_total": 0, "active_total": 0, "simulated_total": 0,
                "industries": [], "state": replace(state, page=1), "chips": []}
    in_campaign = Company.campaign_id == campaign.id
    is_excluded = Company.discovery_status == "excluded"
    # Excluded discovery records are kept for review but are not candidates: hidden unless asked for.
    scope = is_excluded if state.excluded else (Company.discovery_status.is_(None) | ~is_excluded)
    where = [scope]
    if state.stage:
        where.append(Company.pipeline_stage == PipelineStage(state.stage))
    if state.filter:
        where.append(Company.is_simulated.is_(False))
    if state.filter == "missing_evidence":
        where.append(~select(ResearchEvidence.id).where(ResearchEvidence.company_id == Company.id).exists())
    elif state.filter == "needs_verification":
        where.append(Company.verification_status != VerificationStatus.VERIFIED)

    rows = service.load_company_rows(session, config, campaign.id, where=where, include_manual=True)
    result = service.query_companies(
        rows, q=state.q, industry=state.industry, verification=state.verification,
        completeness_filter=state.completeness, include_excluded=True, sort=state.sort, direction=state.dir,
        page=state.page, page_size=state.size, fit={key: value["fit"] for key, value in (research or {}).items()},
    )
    state = replace(state, page=result["page"])
    keys = session.scalars(select(Company.industry).where(in_campaign, scope).distinct())
    industries = {k or "unknown": service.industry_label(config, k) for k in keys}
    industries["unknown"] = "Industry not known"
    if state.industry:
        industries.setdefault(state.industry, service.industry_label(config, state.industry))
    active, excluded = _count(session, in_campaign, Company.discovery_status.is_(None) | ~is_excluded), _count(session, in_campaign, is_excluded)
    return {
        # The rows are shared between requests: what research proposes is added to copies only.
        "rows": [row | {"research": (research or {}).get(row["id"])} for row in result["items"]],
        "simulated_total": _count(session, in_campaign, scope, Company.is_simulated.is_(True)), "total": result["total"], "pages": result["pages"],
        "all_total": excluded if state.excluded else active, "active_total": active, "excluded_total": excluded,
        "industries": sorted(industries.items(), key=lambda kv: (kv[0] == "unknown", kv[1])),
        "state": state, "chips": _chips(state, industries),
    }


def _chips(state: ListState, industries: dict[str, str]) -> list[dict[str, str]]:
    labels = {
        "q": f"\u201c{state.q}\u201d", "industry": industries.get(state.industry, ""),
        "verification": VERIFICATION_LABELS.get(state.verification), "completeness": COMPLETENESS_LABELS.get(state.completeness),
        "stage": f"Stage: {STAGE_LABELS.get(state.stage)}", "filter": EVIDENCE_FILTERS.get(state.filter),
    }
    return [{"key": k, "label": label, "url": state.url(**{k: ""})} for k, label in labels.items() if getattr(state, k)]


# ------------------------------------------------------------------------------------ identity
def company_initials(name: str) -> str:
    """Two characters from the name, without its legal form: "Meissner Bolte & Partner GbR" gives MB."""
    words = _WORD.findall(name)
    words = [w for w in words if w.lower() not in _LEGAL_FORMS] or words
    if not words:
        return "?"
    return (words[0][0] + words[1][0] if len(words) > 1 else words[0][:2]).upper()


def company_logo(domain: str | None) -> str | None:
    """URL of a logo file someone placed in ``static/img/logos`` under the company's domain. Nothing is downloaded."""
    if not domain or not _DOMAIN.fullmatch(domain):
        return None
    return next((f"/static/img/logos/{domain}{ext}" for ext in (".svg", ".png", ".webp") if (LOGO_DIR / f"{domain}{ext}").is_file()), None)
