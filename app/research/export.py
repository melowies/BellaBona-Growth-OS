"""The CSV of all researched companies: proposals from the research database beside name, address and industry of the company
record. What nobody found is written as "unknown", never left empty and never as 0.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from app.db.models import Company
from app.discovery.service import csv_safe
from app.research import fact_words as say
from app.research.display import plain_tree, visible, web_link
from app.research.facts import CONTESTED, EXPIRED, SITE_HEADCOUNT, UNKNOWN, Fact
from app.research.prospects import Profile
from app.research.scoring import only_in_imprint
from app.research.scoring_config import EXCLUDED, ScoringRules
from app.research.store import ResearchStore

NOT_KNOWN = "unknown"
CELL_LIMIT = 32_000  # Excel takes 32,767 characters and spreads the rest over other rows
PROPOSED = "Proposed, not confirmed by a person"
COLUMNS = (
    "result_type", "calculated_for", "ranking", "company_id", "company_name", "website", "site_address", "city", "industry",
    "site_employees", "site_headcount_type", "site_headcount_confidence", "site_headcount_method", "company_wide_employees", "on_site_presence_evidence",
    "canteen_status", "existing_lunch_solution", "employee_benefits", "decision_maker_name", "decision_maker_role", "decision_maker_source",
    "buying_signals", "buying_signal_dates", "evidence_urls", "icp_eligibility", "score", "score_possible", "score_level", "score_breakdown", "reasons_for_priority",
    "missing_information", "needs_check_by_person", "notes", "rules_version",
)
_CANTEEN = {"canteen": "In-house canteen", "no_canteen": "No canteen"}
_SOLUTIONS = ("external_provider", "shared_meals", "subsidy", "dissatisfaction")
# Excel in German or Turkish splits a line at semicolons, so a formula may also start behind one inside a text.
_LATER_FORMULA = re.compile(r"(;[\s\"']*)(?=[=+\-@])")
_OPENING = re.compile(r"^(?:Undated|Seen|Page of|Entered|Whole|Worldwide)\b")
_SURE = {"verified": 0, "estimated": 1, "uncertain": 2, UNKNOWN: 3}


@dataclass(frozen=True)
class ExportCompany:
    """One company as the live records and today's facts describe it."""

    name: str
    website: str
    city: str
    industry: str
    address: str
    profile: Profile | None
    facts: list[dict[str, object]] = field(default_factory=list)


def read_companies(
    session_factory: sessionmaker[Session], store: ResearchStore, profile: Callable[[int], Profile | None], ids: Sequence[int], industries: Mapping[str, str],
) -> dict[int, ExportCompany]:
    facts: dict[int, list[dict[str, object]]] = {}
    for r in store.query("SELECT * FROM facts WHERE company_id IN (SELECT value FROM json_each(?)) ORDER BY id", (json.dumps(list(ids)),)):
        row = {"field": r["field"], "value": r["value"], "state": r["state"], "confidence": r["confidence"], "finding_ids": json.loads(r["finding_ids"]), "details": json.loads(r["details"])}
        facts.setdefault(r["company_id"], []).append(plain_tree(row))
    out = {}
    with session_factory() as session:
        for start in range(0, len(ids), 500):
            for c in session.scalars(select(Company).where(Company.id.in_(ids[start: start + 500])).options(selectinload(Company.locations))):
                own = ", ".join(x for x in (c.street, " ".join(p for p in (c.postal_code, _known(c.city)) if p)) if x) if c.street else ""
                out[c.id] = ExportCompany(
                    c.name, c.website or "", _known(c.city), industries.get(c.industry, c.industry.replace("_", " ")) if _known(c.industry) else "", own, profile(c.id), facts.get(c.id, []))
    return out


def _known(value: str | None) -> str:
    return "" if (value or "").strip().lower() in ("", "unknown") else str(value)


def export_file(
    entries: Iterable[Mapping[str, object]], companies: Mapping[int, ExportCompany], ranks: Mapping[int, Mapping[str, object]], rules: ScoringRules, today: str,
) -> tuple[str, str]:
    """Ranked companies first, then the open ones by points, then the excluded ones."""
    listed = [e for e in entries if e["company_id"] in companies]
    listed.sort(key=lambda e: (
        ranks[e["company_id"]]["rank"] if e["company_id"] in ranks else 10**9, not rules.ranked(str(e["state"])), e["state"] == EXCLUDED, -float(e["total"]), str(e["name"]).casefold(), e["company_id"]))
    same = {a["company_id"]: r for r in ranks.values() for a in r["also"]}
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for e in listed:
        number = int(e["company_id"])
        cells = _row(plain_tree(dict(e)), companies[number], ranks.get(number), same.get(number), rules, today)
        writer.writerow([_cell(cells[c]) for c in COLUMNS])
    return f"proposed-research-{today}-{len(listed)}.csv", "\ufeff" + buffer.getvalue()


def _cell(value: object) -> object:
    if isinstance(value, str):
        value = _LATER_FORMULA.sub(lambda m: m.group() if m.group().endswith("'") else m.group() + "'", str(csv_safe(visible(value).strip())))
        value = value if len(value) <= CELL_LIMIT else value[:CELL_LIMIT - 1] + "\u2026"
    return NOT_KNOWN if value is None or str(value).lower() in ("", NOT_KNOWN) else value


def _joined(parts: Iterable[object]) -> str:
    """Several statements in one cell. A program that splits at the semicolon must not find a formula behind it either."""
    return "; ".join(dict.fromkeys(str(csv_safe(str(p).strip())) for p in parts if p))


def _holds(fact: Mapping[str, object]) -> bool:
    return fact["state"] != EXPIRED


def _described(fact: Mapping[str, object], industries: Mapping[str, str] | None = None) -> str:
    """The fact with whatever keeps it from being certain."""
    limits = [w for w in ("contested" if fact["state"] == CONTESTED else None, _age(fact)) if w]
    return say.value(fact, industries or {}) + (f" ({', '.join(limits)})" if limits else "")


def _age(fact: Mapping[str, object]) -> str:
    state = say.freshness(fact)
    return "" if state in ("current", "upcoming", None) else say.FRESHNESS[state].lower()


def _inline(text: str) -> str:
    """Words from `fact_words` inside a sentence. Months, towns and countries keep their capital."""
    return _OPENING.sub(lambda m: m.group().lower(), text)


def _site(company: ExportCompany) -> dict[str, object] | None:
    """The headcount of the site that matters: inside the search area, then the best known, then the largest."""
    inside = company.profile.inside if company.profile else ()
    found = [f for f in company.facts if f["field"] == SITE_HEADCOUNT]
    here = [f for f in found if any(s.is_at(f["details"]["site"]) for s in inside)]
    known = lambda f: (_SURE[f["details"]["label"]], -int(f["details"].get("low") or 0), say.site_address(f))  # noqa: E731
    return min(here or [f for f in found if f["details"].get("known_site")] or found, key=known, default=None)


def _people(e: Mapping[str, object], company: ExportCompany) -> list[dict[str, object]]:
    """The person who counts for the score first."""
    first = {f["value"] for f in e["components"]["people"]["facts"]}
    found = [f for f in company.facts if f["field"] == "decision_maker" and _holds(f)]
    return sorted(found, key=lambda f: (f["value"] not in first, f["state"] == CONTESTED, f["details"].get("persona") is None, only_in_imprint(Fact(**f)), str(f["value"])))


def _links(facts: Iterable[Mapping[str, object]]) -> list[str]:
    return list(dict.fromkeys(str(i["url"]) for f in facts for i in say.supporting(f) if web_link(i.get("url"))))


def _quoted(fact: Mapping[str, object]) -> str:
    quotation = next((str(i["quotation"]) for i in say.supporting(fact) if i.get("quotation")), "")
    short = quotation if len(quotation) <= 200 else quotation[:200].rsplit(" ", 1)[0] + "\u2026"
    return _described(fact) + (f': "{short}"' if short else "")


def _signal(fact: Mapping[str, object]) -> str:
    """Keep the complete evidence with each event when the CSV leaves the app."""
    items = say.supporting(fact)
    return " | ".join(str(p) for p in (
        _described(fact), say.date_words(fact), _confidence(fact),
        say.FRESHNESS.get(say.freshness(fact), "Undated"), fact["details"].get("relevance"),
        *(f'"{i.get("quotation") or ""}" {i.get("url") or ""}' for i in items),
    ) if p)


def _row(
    e: Mapping[str, object], company: ExportCompany, rank: Mapping[str, object] | None, same: Mapping[str, object] | None, rules: ScoringRules, today: str,
) -> dict[str, object]:
    of = lambda name: [f for f in company.facts if f["field"] == name and _holds(f)]  # noqa: E731
    site, people = _site(company), _people(e, company)
    d = site["details"] if site else {"label": UNKNOWN}
    counts = [f for f in of("employee_count") if f["details"].get("scope") not in ("location", "regional")]
    meals = {str(f["value"]): f for f in of("meals")}
    signals = [*of("buying_signal"), *(f for f in of("hiring") if f["details"].get("kind") != "no_vacancies")]
    shown = [f for f in company.facts if _holds(f) and not say.is_unknown(f)]
    excluded = e["state"] == EXCLUDED
    ranking = (f"{rank['rank']} ({rank['tie_break']})" if rank.get("tie_break") else rank["rank"]) if rank else f"same company as {same['name']}, rank {same['rank']}" if same else "not ranked"
    unknown_site = d["label"] == UNKNOWN
    return {
        "result_type": PROPOSED, "calculated_for": today, "ranking": ranking, "company_id": e["company_id"], "company_name": company.name, "website": company.website,
        "site_address": say.site_address(site) if site and site["details"]["site"].get("street") else company.address or (say.site_address(site) if site else ""),
        "city": company.city, "industry": company.industry,
        "site_employees": None if unknown_site else say.people(site), "site_headcount_type": say.CONFIRMED_BY_PERSON if d.get("confirmed_by_person") else say.HEADCOUNT_LABELS[d["label"]] + (f" ({_age(site).lower()})" if site and _age(site) else ""),
        "site_headcount_confidence": None if unknown_site else _confidence(site), "site_headcount_method": d.get("method_text") if not unknown_site else None,
        "company_wide_employees": _joined(f"{say.people(f)} ({', '.join(x for x in (_inline(say.scope(f)), _inline(say.date_words(f)), 'contested' if f['state'] == CONTESTED else '') if x)})" for f in counts),
        "on_site_presence_evidence": _joined(_quoted(f) for f in of("work_type")),
        "canteen_status": _joined(_CANTEEN[k] + _described(f).removeprefix(say.value(f, {})) for k, f in meals.items() if k in _CANTEEN),
        "existing_lunch_solution": _joined(_described(meals[k]) for k in _SOLUTIONS if k in meals),
        "employee_benefits": _joined(_described(f) for f in of("benefit")),
        "decision_maker_name": _joined(f["value"] for f in people), "decision_maker_role": _joined(f"{f['value']}: {f['details'].get('title') or NOT_KNOWN}" for f in people),
        "decision_maker_source": _joined(_links(people)),
        "buying_signals": _joined(_signal(f) for f in signals), "buying_signal_dates": _joined(f"{say.value(f, {})}: {_inline(say.date_words(f))}" for f in signals),
        "evidence_urls": _joined(_links(shown)), "icp_eligibility": rules.file.states[str(e["state"])].label,
        "score": "no points (excluded)" if excluded else e["total"], "score_possible": "no points (excluded)" if excluded else e["possible"], "score_level": e["level"] or "none, not ranked",
        "score_breakdown": "no points (excluded)" if excluded else _joined(f"{c['label']} {c['points']:g} of {c['maximum']:g}" for c in e["components"].values()),
        "reasons_for_priority": e["explanation"]["text"], "missing_information": _missing(e),
        "needs_check_by_person": _joined(dict.fromkeys(f"{say.FIELDS[str(f['field'])]}: {say.value(f, {})}" for f in shown if say.needs_check(f))) or "none",
        "notes": _joined(n["text"] for n in e["notes"]) or "none", "rules_version": e["rules_version"],
    }


def _confidence(fact: Mapping[str, object]) -> str:
    return say.CONFIDENCE.get(str(fact["confidence"]), NOT_KNOWN)


def _missing(e: Mapping[str, object]) -> str:
    open_criteria = [f"{c['label']}: {c['text']}" for c in e["criteria"] if c["state"] == "open"]
    return _joined([*open_criteria, *(m["text"] for m in e["missing"])]) or "none"
