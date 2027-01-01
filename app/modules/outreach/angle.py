"""Which fact is the strongest commercial reason to write to a company. The drafts and the sales brief both ask here, so
they never disagree.

Order: something about lunch itself, a dated change at the site, the way of working, the size of the site, vacancies, then
benefits close to the lunch break. What the reader cares about (persona.prefers) decides only inside one of these groups.
A general benefit such as a pension is no reason to order lunch: it is used only when nothing else is known, and only once."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.modules.outreach.config import OutreachConfig, Persona
from app.modules.outreach.facts import CONTACT, CompanyFact

_CHANGES = ("new_site", "relocation", "expansion", "construction_start", "return_to_office", "headcount_growth", "workplace_change", "benefits_initiative")
_STRONG = (
    ("lunch", ("meals",)),
    ("site_change", tuple(f"buying_signal:{c}" for c in _CHANGES)),
    ("work_type", ("work_type",)),
    ("site_size", ("site_headcount", "employee_count")),
    ("vacancy", ("hiring", "buying_signal:relevant_vacancy")),
)
_NEAR_LUNCH = ("benefit:drinks_snacks", "benefit:flexible_hours", "benefit:events")
_OFFICE_ROLE = re.compile(r"(?i)engineer|entwickl|developer|ingenieur|manager|consultant|berater|sales|vertrieb|marketing|controll|projekt|informatik|sachbearbeit|kauf(?:mann|frau|leute)")


@dataclass(frozen=True)
class Angle:
    key: str  # "lunch", "site_change", "work_type", "site_size", "vacancy", "benefit", "location"
    facts: tuple[CompanyFact, ...]  # the evidence, each with its quotation and source


def rank_angles(facts: Sequence[CompanyFact], persona: Persona, config: OutreachConfig, benefits_together: int = 1) -> list[Angle]:
    """Every reason the facts give, the strongest first. A company without any has its town at most."""
    def has_text(f: CompanyFact) -> bool:
        return f.kind in config.fact_texts or f.kind.split(":")[0] in config.fact_texts

    def wanted(f: CompanyFact) -> int:
        return next((n for n, k in enumerate(persona.prefers) if f.is_a([k])), len(persona.prefers))

    usable = [f for f in facts if f.kind != CONTACT and has_text(f)]
    # Several open positions are one thing to say: the most telling title, first one in a buyer's own area, and never a second sentence about hiring.
    roles = [f for f in usable if f.is_a(["hiring", "buying_signal:relevant_vacancy"])]
    if roles:
        best = min(roles, key=lambda f: (f.kind != "hiring:role", not f.persona, not _OFFICE_ROLE.search(f.words), len(f.words)))
        usable = [f for f in usable if f not in roles or f is best]
    order = [f"benefit:{key}" for key in config.benefit_words]
    benefits = sorted((f for f in usable if f.is_a(["benefit"])), key=lambda f: (wanted(f), order.index(f.kind) if f.kind in order else len(order)))
    near = [f for f in benefits if f.is_a(_NEAR_LUNCH)]
    angles = [Angle(key, (f,)) for key, kinds in _STRONG for f in sorted((f for f in usable if f.is_a(kinds)), key=wanted)]
    angles += [Angle("benefit", tuple(near[i:i + benefits_together])) for i in range(0, len(near), benefits_together)]
    if not angles and benefits:
        angles = [Angle("benefit", tuple(benefits[:benefits_together]))]
    return angles or [Angle("location", (f,)) for f in usable if f.kind == "location"][:1]


def best_angle(facts: Sequence[CompanyFact], persona: Persona, config: OutreachConfig) -> Angle | None:
    return next(iter(rank_angles(facts, persona, config)), None)
