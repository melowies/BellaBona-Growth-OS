"""What the company page and the ranking show of a research result. Words come from `fact_words`, texts are already cleaned
by `results`, and the templates escape them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import i18n
from app.db.models import Company
from app.research import fact_words as say
from app.research.display import plain_tree, web_link
from app.research.facts import CONTESTED, EXPIRED, SITE_HEADCOUNT, VERIFIED
from app.research.phrases import ROLE
from app.research.prospects import HEADCOUNT, OPEN
from app.research.results import REGISTER, CompanyResults
from app.research.scoring_config import ESTIMATED_FIT, EXCLUDED, ICP_MATCH, NEEDS_RESEARCH, ON_SITE, ScoringRules
from app.research.sources.base import NO_MATCH, OK
from app.web.evidence import CANTEEN_LABELS, shorten
from app.web.research_view import _count, _home, reason

GROUPS = (
    ("Workforce", (SITE_HEADCOUNT, "employee_count", "work_type")), ("People", ("decision_maker",)), ("Food and benefits", ("meals", "benefit")),
    ("Signals", ("buying_signal", "hiring")), ("Company", ("legal_name", "website", "industry", "location", "site_list", "company_status")),
)
QUOTE_LIMIT, VALUE_LIMIT = 600, 200
SOURCES = {"website": "Company website", "proposed_website": "Possible website of the company", "job_portal": "Job portal of the company", REGISTER: "Company register (GLEIF)", "wikipedia": "Wikipedia"}
_PAGES = {"imprint": "Imprint", "home": "Home page", "about": "About page", "team": "Team page", "careers": "Careers page", "benefits": "Benefits page", "locations": "Locations page", "job": "Job advertisement",
          "press": "Press page", "report": "Report", "facts": "Facts page", "register": "Register entry", "parent": "Register entry of the parent company", "encyclopedia": "Encyclopedia", "live": "Company record"}
_STATUS = {
    OK: "Read", "reserved": "Reserved against automated evaluation", "blocked": "Not allowed by the website", "unreachable": "Not reachable", "other_site": "Belongs to another website", "no_text": "No readable text",
    "wrong_type": "Not a readable file type", "too_large": "Too large", NO_MATCH: "No entry that is certainly this company", "encrypted": "Encrypted PDF", "scanned": "Scanned PDF without text", "broken": "Damaged file",
}
_ROLES = {"earlier": "Earlier statement, no longer used", "differs": "Differs from what a person confirmed", "conflicts": "One of several statements that disagree"}
_ICONS = {"high": "circle-check", "medium": "circle-minus", "low": "circle-dashed", CONTESTED: "alert"}
# The tick is kept for what a person confirmed.
_HEADCOUNT_ICONS = {"person": "circle-check", "stated": "file-search", "estimated": "circle-approx", "uncertain": "circle-dashed", "unknown": "circle-dashed"}


# ------------------------------------------------------------------ the company record, only to name a difference
def live_record(session: Session, company_id: int) -> dict[str, Any] | None:
    company = session.scalar(select(Company).where(Company.id == company_id).options(selectinload(Company.locations)))
    if company is None:
        return None
    return {
        "legal_name": company.legal_name, "headcount": company.company_wide_employee_count, "canteen": CANTEEN_LABELS.get(company.canteen_status.value), "website": company.website,
        "sites": {(p.city, p.postal_code, p.street): p.location_employee_count for p in company.locations}}


def _record_says(fact: Mapping[str, Any], live: Mapping[str, Any]) -> str | None:
    """A neutral note where the company record holds something else."""
    field, d = fact["field"], fact["details"]
    if field in (SITE_HEADCOUNT, "employee_count"):
        site = d.get("site") or {}
        if field == SITE_HEADCOUNT:
            stored = live["sites"].get((site.get("town"), site.get("postcode"), site.get("street")))
        else:
            stored = live["headcount"] if d.get("scope") not in ("location", "regional") else None
        same = stored is not None and d.get("high") is not None and (d["low"] or 0) <= stored <= d["high"] and d.get("label") not in ("uncertain", "unknown")
        return f"The company record says {stored:,}." if stored is not None and not same else None
    if field == "meals" and fact["value"] in ("canteen", "no_canteen", "external_provider") and live["canteen"]:
        mine = {"canteen": "In-house canteen", "no_canteen": "No canteen", "external_provider": "External provider"}[fact["value"]]
        return f"The company record says: {live['canteen'].lower()}." if mine != live["canteen"] else None
    if field == "legal_name" and live["legal_name"] and live["legal_name"].casefold() != str(fact["value"]).casefold():
        return f"The company record says: {plain_tree(live['legal_name'])}."
    return None


# ------------------------------------------------------------------ evidence
def _cut(text: str) -> dict[str, str | None]:
    """A long quotation in short, with the whole text to open."""
    return {"quote": text, "short": None} if len(text) <= QUOTE_LIMIT else {"quote": text, "short": shorten(text, QUOTE_LIMIT)}


def _item(item: Mapping[str, Any], fact: Mapping[str, Any], sources: Mapping[int, Mapping[str, Any]]) -> dict[str, Any]:
    about = {} if item.get("live") else sources.get(item["id"], {})
    live = bool(item.get("live"))
    method = "Taken from the company record" if live else "Read by the AI, then checked by rules" if about.get("method") == "ai" else "Found by rules"
    return _cut(str(item.get("quotation") or "")) | {
        "value": shorten(str(item.get("value") or ""), VALUE_LIMIT), "title": about.get("title") or _PAGES.get(str(item.get("kind")), "Page"), "link": web_link(item.get("url")), "url": item.get("url"),
        "page": item.get("page"), "seen": say.day(item["seen_on"]) if item.get("seen_on") else None, "date": say.item_date(item), "state": say.FRESHNESS.get(str(item.get("state")), ""),
        "role": _ROLES.get(str(item.get("role"))), "scope": say.scope(fact) if fact["field"] == "employee_count" else None, "method": method}


def _notes(fact: Mapping[str, Any]) -> list[str]:
    d = fact["details"]
    out = [f"Based on: {say.words(x)}" for x in d.get("assumptions") or ()] + [say.words(x) for x in d.get("notes") or ()]
    if d.get("replaced_by"):
        out.append(f"A newer statement says: {say.words(d['replaced_by'])}.")
    if d.get("relevance"):
        out.append(str(d["relevance"]))
    if fact["field"] == "decision_maker":
        out.append(ROLE)
    if d.get("markup_says"):
        out.append(f"The markup of the page says {d['markup_says']}.")
    return out


def _fact(fact: Mapping[str, Any], number: int, found: CompanyResults, industries: Mapping[str, str], live: Mapping[str, Any]) -> dict[str, Any]:
    d, field = fact["details"], fact["field"]
    headcount = None
    if field == SITE_HEADCOUNT:
        headcount = "person" if d.get("confirmed_by_person") else "stated" if d["label"] == VERIFIED else d["label"]
    outdated, contested = fact["state"] == EXPIRED, fact["state"] == CONTESTED
    items = [_item(i, fact, found.sources) for i in say.evidence(fact)]
    words = [] if field not in ("meals", "benefit", "buying_signal") else [w for w in d.get("words") or () if w]
    sub = {
        SITE_HEADCOUNT: say.site_address(fact), "employee_count": say.scope(fact) if field == "employee_count" else None, "decision_maker": d.get("title"), "industry": "From the company record",
    }.get(field) or ", ".join(words)
    return {
        "ref": f"fact-{number}", "field": say.FIELDS.get(field, say.capital(say.words(field))), "value": shorten(say.value(fact, industries), VALUE_LIMIT), "sub": shorten(str(sub or ""), VALUE_LIMIT),
        "headcount": headcount and {"key": headcount, "label": say.CONFIRMED_BY_PERSON if headcount == "person" else say.HEADCOUNT_LABELS[d["label"]], "icon": _HEADCOUNT_ICONS[headcount]},
        "unknown": say.is_unknown(fact), "outdated": outdated, "contested": contested, "check": say.needs_check(fact) and not outdated,
        "confidence": say.CONFIDENCE.get(str(fact["confidence"])), "level": fact["confidence"], "icon": _ICONS.get(str(fact["confidence"]), "circle-dashed"),
        "why": say.confidence_reason(fact), "date": say.date_words(fact), "freshness": say.FRESHNESS.get(str(say.freshness(fact)), ""), "disagreement": say.disagreement(fact) if contested else "",
        "record": _record_says(fact, live), "notes": _notes(fact), "statements": items,
        "sources": list(dict.fromkeys(i["link"]["site"] if i["link"] else i["title"] for i in items))}


def _unknown(facts: Sequence[Mapping[str, Any]]) -> list[str]:
    """What nobody found, by name. An outdated statement does not answer the question for today."""
    has = {(f["field"], f["value"] if f["field"] == "meals" else None) for f in facts if f["state"] != EXPIRED and not say.is_unknown(f)}
    fields = {f for f, _ in has}
    meals = {v for f, v in has if f == "meals"}
    return [text for known, text in (
        (SITE_HEADCOUNT in fields, "people at the site"), ("employee_count" in fields, "headcount of the company"), ("work_type" in fields, "way of working"), ("decision_maker" in fields, "contact with a relevant role"),
        (bool(meals & {"canteen", "no_canteen"}), "canteen"), (bool(meals & {"canteen", "external_provider", "shared_meals", "subsidy"}), "existing lunch solution"), ("benefit" in fields, "benefits"),
        ("buying_signal" in fields, "buying signals"), ("hiring" in fields, "vacancies"), ("legal_name" in fields, "legal name"), ("location" in fields, "address stated by the company")) if not known]


# ------------------------------------------------------------------ the whole section
def research_section(data: Mapping[str, Any], live: Mapping[str, Any], industries: Mapping[str, str]) -> dict[str, Any] | None:
    """None if the company was never researched."""
    found: CompanyResults | None = data["results"]
    if found is None:
        return None
    last = data["last"] or {}
    failed = reason(last.get("last_error"))[0] if last.get("state") == "failed" else None
    facts = found.facts or []
    order = {f: n for n, f in enumerate(x for _, fields in GROUPS for x in fields)}
    rows = sorted(enumerate(facts), key=lambda x: (x[1]["state"] == EXPIRED, order.get(x[1]["field"], 99), x[1]["state"] == CONTESTED))
    shown = {n: _fact(f, n, found, industries, live) for n, f in rows}
    current = [(n, f) for n, f in rows if f["state"] != EXPIRED]
    groups = [{"title": title, "facts": [shown[n] for n, f in current if f["field"] in fields]} for title, fields in GROUPS]
    if outdated := [shown[n] for n, f in rows if f["state"] == EXPIRED]:
        groups.append({"title": "Outdated, not used", "facts": outdated})
    # A register or directory without an entry is no page that failed.
    unread = sum(p["status"] not in (OK, NO_MATCH) for p in found.pages)
    read_on = say.day(found.read_at)
    if found.read_at and i18n.language() == "de":
        read_on = i18n.day(date.fromisoformat(str(found.read_at)[:10]))
    summary = f"Researched {read_on}, " if found.read_at else ""
    summary += f"{_count(found.pages_read, 'page')} read" + (f", {unread} could not be read" if unread else "") + "." + (" Proposals, not confirmed by a person." if facts else "")
    notices = [f"The latest research failed: {failed} The results below are older."] if failed and found.facts is not None else []
    if unanswered := (found.stages.get("extract") or {}).get("unanswered"):
        notices.append(f"{_count(len(unanswered), 'question')} left open by the AI, so facts may be missing. Research the company again to complete them.")
    own = sum(f["field"] != "industry" and not say.is_unknown(f) for f in facts)
    if found.facts is None:
        empty = f"The last research failed: {failed}" if failed else "The pages were not evaluated yet. Facts appear here once the research has got that far."
    else:
        empty = None if own else f"No facts found. {_home(found.stages) or _count(found.pages_read, 'page') + ' read without a usable statement.'}"
    return {
        "summary": say.capital(summary), "notices": notices, "empty": empty, "groups": [g for g in groups if g["facts"]], "count": own, "check": any(f["check"] for f in shown.values()),
        "unknown": _unknown(facts) if found.facts is not None and found.pages_read else [], "pages_read": _count(found.pages_read, "page"),
        "rejected": [_rejected(r) for r in found.rejected], "pages": [_page(p) for p in found.pages], "failed": bool(failed),
        "websites": [] if live.get("website") else [{"link": web_link(w["url"]), "url": w["url"], "evidence": w["evidence"]} for w in found.websites]}


def _rejected(r: Mapping[str, Any]) -> dict[str, Any]:
    return _cut(str(r["quotation"])) | {
        "field": say.FIELDS.get(str(r["field"]), say.capital(say.words(r["field"]))), "value": shorten(str(r["value"]), VALUE_LIMIT), "reason": shorten(say.capital(say.words(r["reason"])).rstrip(".") + ".", QUOTE_LIMIT),
        "title": r["title"] or _PAGES.get(str(r["kind"]), "Page"), "link": web_link(r["url"]), "url": r["url"], "page": r["page"]}


def _page(p: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "title": shorten(str(p["title"]), VALUE_LIMIT) or _PAGES.get(str(p["kind"]), "Page"), "link": web_link(p["url"]), "url": p["url"], "read": p["status"] == OK, "seen": say.day(p["seen_on"]),
        "source": SOURCES.get(str(p["source"]), say.capital(say.words(p["source"]))), "status": _STATUS.get(str(p["status"]), say.capital(say.words(p["status"]))),
        "reason": "Same text as another page" if p["status"] == OK and p["copy"] else p["reason"]}


# ------------------------------------------------------------------ the score
_UNDATED, _AGEING = "Taken from undated pages: ", ": the statement is ageing"


def _note(text: str) -> str:
    """A note that lists facts is put together from them, so each fact is translated on its own."""
    if text.startswith(_UNDATED):
        return i18n._(_UNDATED.strip()) + " " + "; ".join(i18n._(part) for part in text.removeprefix(_UNDATED).split("; "))
    fact, ageing, dates = text.partition(_AGEING)
    return f"{i18n._(fact)}{i18n._(ageing)}{dates}" if ageing else text


def score_section(data: Mapping[str, Any], rules: ScoringRules) -> dict[str, Any] | None:
    """The breakdown of a score, every statement with the number of its fact on the same page."""
    score = data["score"]
    if score is None:
        return None
    refs: dict[tuple[object, ...], str] = {}
    for n, f in enumerate(data["results"].facts or []):
        for i in say.evidence(f):
            refs.setdefault((f["field"], i["id"], bool(i.get("live"))), f"fact-{n}")
            refs.setdefault((None, i["id"], bool(i.get("live"))), f"fact-{n}")

    def ref(items: Sequence[Mapping[str, Any]], field: str | None = None) -> str | None:
        keys = [(i["id"], bool(i.get("live"))) for i in items]
        return next((r for f in (field, None) for k in keys if (r := refs.get((f, *k)))), None)

    excluded, state = score["state"] == EXCLUDED, rules.file.states[score["state"]]
    open_items = {m["component"]: m for m in score["missing"] if not m["known_in_part"]}
    components = [{
        "label": c["label"], "points": f"{c['points']:.1f}", "maximum": f"{c['maximum']:g}",
        "facts": [{"text": f["text"], "ref": ref(f["evidence"], f["field"]), "check": _to_check(f)} for f in c["facts"]],
        "none": "Quality and age of the statements above" if key == "evidence" else "Unknown" if key in open_items else "Nothing that earns points",
    } for key, c in score["components"].items()]
    criteria = [{
        "key": c["key"], "state": "estimated" if c["key"] == HEADCOUNT and score["state"] == ESTIMATED_FIT else c["state"], "label": c["label"], "text": c["text"], "ref": ref(c["evidence"]),
        "evidence": [_hint_source(i) for i in c["evidence"]] if c["state"] == "negative" else [],
        "hints": [{"text": h["text"], "ref": ref([h["evidence"]]) if h["evidence"] else None, "source": _hint_source(h["evidence"]) if h["evidence"] else None} for h in c["hints"]],
    } for c in score["criteria"]]
    by_sources = score["state"] == ICP_MATCH and any(_to_check(f) for f in score["components"][ON_SITE]["facts"])
    return {
        "state": score["state"], "label": state.label, "meaning": state.meaning, "by_sources": by_sources, "excluded": excluded, "level": score["level"], "total": f"{score['total']:g}", "possible": f"{score['possible']:g}",
        "sum": f"{score['total']:.1f}", "components": [] if excluded else components, "criteria": criteria, "open": sum(c["state"] == OPEN for c in criteria), "missing": [] if excluded else score["missing"],
        "notes": [{"text": _note(n["text"]), "ref": ref(n["evidence"])} for n in score["notes"]], "rules_version": score["rules_version"], "day": say.day(score["calculated_for"])}


def _to_check(paid: Mapping[str, Any]) -> bool:
    """Whether points rest on a kind of statement that was partly wrong in tests and that no person entered."""
    return paid["field"] in say.CHECKED_BY_PERSON and not any(i.get("quality") == "manual" for i in paid["evidence"])


def _hint_source(item: Mapping[str, Any]) -> dict[str, Any]:
    return _cut(str(item.get("quotation") or "")) | {"link": web_link(item.get("url")), "url": item.get("url"), "date": say.item_date(item)}


# ------------------------------------------------------------------ the ranking
def ranking_view(ranking: Mapping[str, Any]) -> dict[str, Any]:
    ranking = plain_tree(ranking)
    states = {k: s["count"] for k, s in ranking["states"].items()}
    researched, suitable = ranking["researched"], ranking["suitable"]
    waiting = [i18n._(f"{states[k]} {'is' if states[k] == 1 else 'are'} {word}") for k, word in ((NEEDS_RESEARCH, "still open"), (EXCLUDED, "excluded")) if states[k]]
    limit_reached = len(ranking["top"]) < suitable
    return {
        "top": [_entry(e) for e in ranking["top"]], "next": [_entry(e) for e in ranking["next"]], "researched": researched, "note": ranking["note"], "day": say.day(ranking["calculated_for"]),
        "rules_version": ranking["rules_version"], "open": states[NEEDS_RESEARCH],
        "heading": i18n._(f"{suitable} of {_count(researched, 'researched company', 'researched companies')} {'is' if suitable == 1 else 'are'} eligible."),
        "kinds": i18n._(f"Top 10: {ranking['in_top'].get('icp_match', 0)} confirmed by sources, {ranking['in_top'].get('estimated_fit', 0)} with an estimated headcount.") if ranking["top"] else "",
        "all_kinds": i18n._(f"All research matches ({suitable}): {states[ICP_MATCH]} confirmed by sources, {states[ESTIMATED_FIT]} with an estimated headcount.") if suitable else "",
        "short": "" if limit_reached or not researched else " ".join([i18n._("The list is never filled up."), *(f"{w}." for w in waiting)])}


def _entry(e: Mapping[str, Any]) -> dict[str, Any]:
    checked = {c["label"] for c in e["components"].values() if any(_to_check(f) for f in c["facts"])}
    why = e["explanation"]
    return {
        "id": e["company_id"], "name": e["name"], "rank": e.get("rank"), "state": e["state"], "state_label": e["state_label"], "total": f"{e['total']:g}", "possible": f"{e['possible']:g}", "level": e["level"],
        "for": [{"text": f["text"], "points": f"{f['points']:g}", "check": f["component"] in checked, "link": next((x for i in f["evidence"] if (x := web_link(i.get("url")))), None)} for f in why["for"]],
        "unknown": [f"{m['label']}, up to {m['up_to']:g} points" for m in why["unknown"]], "notes": [_note(n["text"]) for n in why["notes"]], "blocked": why["blocked_by"],
        "also": [a["name"] for a in e.get("also") or ()]}
