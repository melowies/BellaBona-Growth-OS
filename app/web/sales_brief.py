"""The sales brief of a Top 10 company: why it is worth a call, and what to do about it. The left half holds what sources
say, each statement with its source; the right half is our advice and is labelled as such. Both are put together by rules
from the score and from the same facts and angle as the drafts, so the brief and the messages never disagree."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from types import SimpleNamespace
from typing import Any

from app import i18n
from app.db.models import Campaign
from app.modules.companies.service import get_company
from app.modules.outreach.angle import best_angle, rank_angles
from app.modules.outreach.facts import CONTACT, CompanyFact, _host, contact_for, suggested_persona
from app.modules.outreach.service import OutreachService
from app.research.display import plain_text, plain_tree, web_link
from app.research.scoring_config import ESTIMATED_FIT
from app.research.service import ResearchService
from app.web.evidence import shorten

QUOTE_LIMIT = 240
# The date of a signal, not the day on which somebody happened to look at the page.
_DATED = ("text", "published", "posted")
# What the reasons for a company are not about: news is "why now", the person has its own point.
_NOT_A_REASON = ("signals", "people", "evidence")
_NEWS = {
    "buying_signal:construction_start": "Construction of a new building has started",
    "buying_signal:new_site": "New site", "buying_signal:relocation": "Relocation", "buying_signal:expansion": "Expansion of a site",
    "buying_signal:return_to_office": "Return to the office", "buying_signal:headcount_growth": "Growing staff",
    "buying_signal:workplace_change": "Change of the workplace", "buying_signal:benefits_initiative": "New benefits",
    "buying_signal:relevant_vacancy": "Open position", "hiring": "Open position",
}
ANGLES = {
    "lunch": ("Lunch as it is today", "Start from how lunch works on site today and ask what is missing."),
    "site_change": ("A change at the site", "Start from the change and offer lunch as a part of it."),
    "work_type": ("The way people work there", "Start from the way of working and ask when a delivery would fit."),
    "site_size": ("The size of the site", "Start from individual choice for a group of this size."),
    "vacancy": ("Open positions", "Start from the hiring: new colleagues order their own lunch."),
    "benefit": ("A benefit close to the lunch break", "Build on what they already offer their staff."),
    "location": ("Only the town is known", "Stay general and ask how lunch works today."),
}


def _basis(fact: CompanyFact) -> str:
    if fact.id.startswith("d:"):
        return "Confirmed by a person"
    return "Verified in the company record" if fact.id.startswith("e:") else "From a cited source, not confirmed by a person"


def _day(value: object) -> str:
    text = str(value or "")[:10]
    try:
        if len(text) == 10:
            return i18n.day(date.fromisoformat(text))
        return f"{text[5:7]}/{text[:4]}" if len(text) == 7 else text
    except ValueError:
        return text


def _dates(found: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """By quotation, the date its source gives for it."""
    return {plain_text(str(i.get("quotation") or "")): str(i["date"])
            for f in found for i in f["details"].get("evidence") or () if i.get("date") and i.get("date_basis") in _DATED}


def _shown(fact: CompanyFact, dates: Mapping[str, str]) -> dict[str, Any]:
    return {"quote": shorten(fact.quotation, QUOTE_LIMIT), "link": web_link(fact.url), "url": fact.url, "basis": _basis(fact),
            "date": _day(dates[fact.quotation]) if fact.quotation in dates else None}


def _reasons(entry: Mapping[str, Any], left_out: Sequence[str], accepted: Sequence[CompanyFact]) -> list[dict[str, Any]]:
    """The strongest parts of the score, each statement with its source. Research about other sites is no reason."""
    def usable(f: Mapping[str, Any]) -> bool:
        kind = f"{f['field']}:{f['value']}"
        excluded = any(kind == k or kind.startswith(k + ":") or f["field"] == k for k in left_out)
        return not excluded or any(a.is_a([f["field"]]) for a in accepted)

    parts = sorted((c for k, c in entry["components"].items() if k not in _NOT_A_REASON and c["points"] > 0), key=lambda c: -c["points"])
    out = []
    for part in parts:
        for f in [f for f in part["facts"] if usable(f)][:1]:
            link = next((x for e in f["evidence"] if (x := web_link(e.get("url")))), None)
            out.append({"text": f["text"], "points": f"{part['points']:g}", "link": link})
    return out[:3]


def _risk(entry: Mapping[str, Any], facts: Sequence[CompanyFact], left_out: Sequence[str], contact: CompanyFact | None, strongest: CompanyFact | None) -> str:
    """The one thing most likely to spoil the first conversation."""
    if entry["state"] == ESTIMATED_FIT or "site_headcount" in left_out:
        return "The number of people at this site is not confirmed. Ask for it before anything else."
    if any(f.kind == "meals:canteen" for f in facts):
        return "There is already a canteen. Offer an addition to it, not a replacement."
    if any(f.kind == "meals:external_provider" for f in facts):
        return "Another supplier already provides lunch. Offer an addition, not a replacement."
    if left_out:
        return "Part of the research is about other sites and is left out. Ask what applies to this one."
    if contact is None:
        return "Nobody can be addressed by name, so the message may not reach the right person."
    if strongest is not None and strongest.id.startswith("p:"):
        return "No person has confirmed the strongest statement. Check its source before you use it."
    return "Nothing shows that they are looking for a lunch offer. Do not assume a problem."


def brief_view(outreach: OutreachService, research: ResearchService, company_id: int) -> dict[str, Any] | None:
    """None for a company that is not in the Top 10 of its city."""
    language = i18n.language()
    config = outreach.language(language)
    with outreach.sessions("real")() as session:
        company = get_company(session, company_id)
        if company.is_simulated:
            return None
        campaign = session.get(Campaign, company.campaign_id)
        top = plain_tree(research.ranking(city=campaign.city if campaign else None))["top"]
        entry = next((e for e in top if int(e["company_id"]) == company_id), None)
        if entry is None:
            return None
        # The same facts as the drafts: accepted ones, and cited ones nobody decided about.
        facts = outreach._current(session, company, config, True)
        left_out = config.excluded_research.get(_host(company.website), ())
    results = research.results(company_id)["results"]
    dates = _dates(results.facts or () if results else ())
    # The public demo masks names, and the drafts' checks then drop the person. The role is still the one the drafts were written for.
    masked = set() if "decision_maker" in left_out else {
        f["details"].get("persona") for f in (results.facts or () if results else ()) if f["field"] == "decision_maker" and "removed]" in str(f["value"])}
    persona = suggested_persona([*facts, *(SimpleNamespace(kind=CONTACT, persona=p) for p in masked)], outreach.config)
    preferences = config.personas[persona]
    angle = best_angle(facts, preferences, config)
    strongest = angle.facts[0] if angle else None
    news = next((f for a in rank_angles(facts, preferences, config) if a.key in ("site_change", "vacancy") for f in a.facts if f.quotation in dates), None)
    contact = contact_for(facts, persona)
    hidden = contact is None and persona in masked
    titles = next(p for p in outreach.app_config.personas.personas if p.key == persona)
    if strongest is not None and strongest.id.startswith("p:"):
        action = "Check the source of the strongest evidence, then read the first email."
    elif contact is None:
        action = "Find out who is responsible, then read the first email to this role."
    else:
        action = "Read the first email and decide whether you agree with it. Nothing is sent."
    label, advice = ANGLES[angle.key if angle else "location"]
    return {
        "rank": entry["rank"], "state_label": entry["state_label"], "reasons": _reasons(entry, left_out, [f for f in facts if f.id.startswith("d:")]),
        "now": _shown(news, dates) | {"what": _NEWS.get(news.kind, "Open position" if news.is_a(["hiring"]) else "Change at the site")} if news else None,
        "strongest": _shown(strongest, dates) if strongest else None,
        "role": getattr(titles, f"title_{language}", titles.title_en),
        "contact": {"name": contact.words, "basis": _basis(contact), "link": web_link(contact.url)} if contact else None, "hidden": hidden,
        "angle": label, "advice": advice, "risk": _risk(entry, facts, left_out, contact, strongest), "action": action,
        "href": f"/outreach?company={company_id}&persona={persona}&language={config.language}",
    }
