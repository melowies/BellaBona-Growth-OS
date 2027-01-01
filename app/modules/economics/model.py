"""The forecast: from the assumptions to leads, budget and cost per qualified lead. Plain arithmetic, no database."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app import i18n
from app.modules.economics.config import EconomicsConfig

TARGET = 20


@dataclass(frozen=True)
class Channel:
    label: str
    budget: float
    leads: float
    qualified: float

    @property
    def cost(self) -> float | None:
        """Per qualified lead, before tastings and reserve. None if the channel brings nobody."""
        return self.budget / self.qualified if self.qualified else None


@dataclass(frozen=True)
class BudgetRow:
    group: str
    label: str
    amount: float
    shown: int


@dataclass(frozen=True)
class Forecast:
    found: float
    contacted: float
    outbound: Channel
    linkedin: Channel
    meta: Channel
    budget: list[BudgetRow]
    total: float
    qualified: float
    cost: float | None
    ads_for_target: float | None  # advertising budget that brings exactly 20 leads at these rates; None if ads bring nobody
    shift_cost: float | None
    hours: float
    cost_with_time: float | None
    builds: dict[str, float]

    @property
    def channels(self) -> tuple[Channel, ...]:
        return (self.outbound, self.linkedin, self.meta)

    @property
    def replied(self) -> float:
        return sum(c.leads for c in self.channels)

    @property
    def double_cost(self) -> float | None:
        return None if self.cost is None else self.cost * 2


def whole_euros(amounts: list[float]) -> list[int]:
    """Rounded so that the shown parts add up to the shown total."""
    out = [int(a) for a in amounts]
    missing = int(sum(amounts) + 0.5) - sum(out)
    for i in sorted(range(len(amounts)), key=lambda i: out[i] - amounts[i])[:missing]:
        out[i] += 1
    return out


def calculate(config: EconomicsConfig, v: dict[str, float]) -> Forecast:
    run = config.running
    contacted = v["companies_found"] * v["contactable_share"] / 100
    called = contacted * v["call_share"] / 100
    letters = contacted * (v["postage"] + v["letter_production"])
    calls = called * v["calls_per_company"] * v["call_minutes"] * v["phone_minute_price"]
    replies = contacted * v["letter_reply_rate"] / 100 + called * v["call_success_rate"] / 100
    outbound = Channel("Letter and human call", letters + calls + v["phone_number_price"], replies, replies * v["outbound_qualified_rate"] / 100)

    def ads(label: str, key: str) -> Channel:
        leads = v[f"{key}_budget"] / v[f"{key}_cpl"]
        return Channel(label, v[f"{key}_budget"], leads, leads * v[f"{key}_qualified_rate"] / 100)

    linkedin, meta = ads("LinkedIn ads", "linkedin"), ads("Meta ads", "meta")
    qualified = outbound.qualified + linkedin.qualified + meta.qualified
    research_power = contacted * run.research_hours_per_company * run.computer_kw * v["electricity_price"]
    creative_power = run.creative_hours * run.computer_kw * v["electricity_price"]
    tastings = qualified * v["tasting_share"] / 100 * v["tasting_portions"] * v["meal_price"]

    rows = [
        ("Tools", "Hosting, phone number, electricity", v["hosting_price"] + v["phone_number_price"] + research_power + creative_power),
        ("Ads", linkedin.label, linkedin.budget),
        ("Ads", meta.label, meta.budget),
        ("Other", "Letters and call minutes", letters + calls),
        ("Other", "Tastings", tastings),
    ]
    reserve = sum(r[2] for r in rows) * v["reserve_share"] / 100
    rows.append(("Other", f"Reserve, {v['reserve_share']:g}%", reserve))
    shown = whole_euros([r[2] for r in rows])
    total = sum(r[2] for r in rows)
    cost = total / qualified if qualified else None

    ad_budget, ad_qualified = linkedin.budget + meta.budget, linkedin.qualified + meta.qualified
    open_leads = max(TARGET - outbound.qualified, 0)
    ads_for_target = 0.0 if not open_leads else ad_budget * open_leads / ad_qualified if ad_qualified else None

    hours = (contacted + linkedin.leads + meta.leads) * v["minutes_per_contact"] / 60 + v["fixed_hours"]
    return Forecast(
        found=v["companies_found"], contacted=contacted, outbound=outbound, linkedin=linkedin, meta=meta,
        budget=[BudgetRow(*row, shown=s) for row, s in zip(rows, shown, strict=True)], total=total, qualified=qualified, cost=cost,
        ads_for_target=ads_for_target, shift_cost=_after_shift(total, qualified, linkedin, meta, v["reserve_share"]), hours=hours,
        cost_with_time=(total + hours * v["hourly_cost"]) / qualified if qualified else None,
        builds={"lead_engine": research_power, "outreach": outbound.budget, "creative": creative_power, "inbound": v["hosting_price"]},
    )


def _after_shift(total: float, qualified: float, linkedin: Channel, meta: Channel, reserve: float) -> float | None:
    """Cost per lead if every channel brings half as many, the dearer ad channel stops and half its budget goes to the cheaper one.

    Everything else stays in the budget, so the effect is rather understated.
    """
    if linkedin.cost is None or meta.cost is None:
        return None
    dear, cheap = (linkedin, meta) if linkedin.cost >= meta.cost else (meta, linkedin)
    moved = dear.budget / 2
    leads = (qualified - dear.qualified) / 2 + moved / (cheap.cost * 2)
    return (total - moved * (1 + reserve / 100)) / leads


def euro(amount: float | None, digits: int = 0) -> str:
    """In the format of the interface language."""
    if amount is None:
        return i18n._("not possible")
    if not digits and 0 < amount < 1:
        return f"{i18n._('under')} {i18n.euro(1)}"
    return i18n.euro(amount, digits)


def count(number: float) -> str:
    """One decimal below 100, because 3.2 leads and 3 leads are not the same plan."""
    return i18n.number(number, 0 if number >= 100 or round(number, 1) == int(round(number, 1)) else 1)


@dataclass(frozen=True)
class Scenario:
    label: str
    qualified: float
    total: float
    cost: float | None


def scenarios(config: EconomicsConfig, v: dict[str, float], matches: int | None = None) -> list[Scenario]:
    """What happens to the same plan if one assumption turns out wrong. `matches`: research matches of today."""
    cases = [
        ("As planned", {}),
        ("Ad leads qualify half as often", {k: v[k] / 2 for k in ("linkedin_qualified_rate", "meta_qualified_rate")}),
        ("An ad lead costs twice as much", {k: v[k] * 2 for k in ("linkedin_cpl", "meta_cpl")}),
    ]
    if matches is not None and v["companies_found"]:
        cases.append(("Letters only to today's research matches", {"contactable_share": min(matches / v["companies_found"] * 100, 100)}))
    out = []
    for label, change in cases:
        f = calculate(config, v | change)
        out.append(Scenario(label, f.qualified, f.total, f.cost))
    return out


# The assumptions a team can be wrong about, in funnel terms. Prices on a price list are left out.
DRIVERS = ("linkedin_cpl", "linkedin_qualified_rate", "meta_cpl", "meta_qualified_rate", "letter_reply_rate",
           "call_success_rate", "outbound_qualified_rate", "meal_price")
SWING = 0.3


@dataclass(frozen=True)
class Driver:
    group: str
    label: str
    better: float  # cost per qualified lead if this assumption is 30% kinder
    worse: float
    low: float  # position and width of the bar, in percent of the scale shared by all rows
    width: float


def drivers(config: EconomicsConfig, v: dict[str, float]) -> list[Driver]:
    """Which assumption moves the cost per qualified lead most: one at a time, 30% up and 30% down. Largest first."""
    limits = {i.key: i for i in config.inputs}
    rows = []
    for key in DRIVERS:
        item = limits[key]
        costs = [calculate(config, v | {key: min(max(v[key] * factor, item.min), item.max)}).cost for factor in (1 - SWING, 1 + SWING)]
        if None not in costs:
            rows.append((item.group, item.label, min(costs), max(costs)))
    if not rows:
        return []
    start, end = min(r[2] for r in rows), max(r[3] for r in rows)
    scale = (end - start) or 1
    return [Driver(group, label, better, worse, (better - start) / scale * 100, (worse - better) / scale * 100)
            for group, label, better, worse in sorted(rows, key=lambda r: r[2] - r[3])]


def cost_basis(config: EconomicsConfig, v: dict[str, float]) -> dict[str, float] | None:
    """Why a worse scenario does not simply double the cost: part of the budget is only spent per qualified lead.

    Worked through for the ad price doubled: fixed + leads x per_lead = total, and total / leads = cost.
    """
    planned = calculate(config, v)
    worse = calculate(config, v | {k: v[k] * 2 for k in ("linkedin_cpl", "meta_cpl")})
    if planned.cost is None or worse.cost is None:
        return None
    per_lead = v["tasting_share"] / 100 * v["tasting_portions"] * v["meal_price"] * (1 + v["reserve_share"] / 100)
    return {"per_lead": per_lead, "fixed": worse.total - worse.qualified * per_lead, "leads": worse.qualified, "total": worse.total,
            "cost": worse.cost, "planned": planned.cost, "twice": planned.cost * 2}


def double_cost_texts(config: EconomicsConfig, f: Forecast) -> dict[str, Any]:
    def twice(cost: float | None) -> str:
        return euro(None if cost is None else cost * 2)

    words = {
        "linkedin_limit": twice(f.linkedin.cost), "meta_limit": twice(f.meta.cost), "shift_cost": euro(f.shift_cost), "double_cost": euro(f.double_cost),
        "outbound_cost": euro(f.outbound.cost), "total": euro(f.total), "double_leads": count(f.qualified / 2),
        "double_total": euro(None if f.double_cost is None else f.double_cost * TARGET),
    }
    return {**words, "trigger": i18n._(config.double_cost.trigger).format(**words), "actions": [i18n._(a).format(**words) for a in config.double_cost.actions]}
