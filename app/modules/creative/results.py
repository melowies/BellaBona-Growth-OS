"""Which creative won? Click rates with their uncertainty, so that chance is not called a winner."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import sqrt

from app.db.models import CreativeAsset

_Z = 1.96  # 95 percent


@dataclass(frozen=True)
class Rate:
    clicks: int
    impressions: int
    leads: int = 0

    @property
    def value(self) -> float:
        return self.clicks / self.impressions if self.impressions else 0.0

    @property
    def low(self) -> float:
        """Lower end of the 95 percent range (Wilson). Few impressions give a low value."""
        n, p = self.impressions, self.value
        if not n:
            return 0.0
        return (p + _Z**2 / (2 * n) - _Z * sqrt(p * (1 - p) / n + _Z**2 / (4 * n**2))) / (1 + _Z**2 / n)

    @property
    def high(self) -> float:
        n, p = self.impressions, self.value
        if not n:
            return 1.0
        return (p + _Z**2 / (2 * n) + _Z * sqrt(p * (1 - p) / n + _Z**2 / (4 * n**2))) / (1 + _Z**2 / n)


def click_rate(clicks: int | None, impressions: int | None) -> float | None:
    return clicks / impressions if impressions and clicks is not None else None


def cost_per(spend: float | None, count: int | None) -> float | None:
    """Cost per lead or per qualified lead. None ("not available") without a spend or without a lead."""
    return spend / count if spend is not None and count else None


@dataclass(frozen=True)
class Standing:
    key: str
    rate: Rate
    clear: bool  # better than the average of the others with 95 percent certainty


def _sum(assets: Iterable[CreativeAsset]) -> Rate:
    rows = list(assets)
    return Rate(sum(a.clicks or 0 for a in rows), sum(a.impressions or 0 for a in rows), sum(a.leads or 0 for a in rows))


def measured(assets: Iterable[CreativeAsset]) -> list[CreativeAsset]:
    """Creatives with figures. As soon as genuine ones exist, sample figures no longer count."""
    rows = [a for a in assets if a.impressions]
    return [a for a in rows if not a.figures_simulated] or rows


def rank(groups: dict[str, list[CreativeAsset]], min_impressions: int) -> list[Standing]:
    """Best first, by the lower end of the range. Groups with too few impressions are left out."""
    rates = {key: _sum(rows) for key, rows in groups.items()}
    total = _sum(a for rows in groups.values() for a in rows)
    standings = []
    for key, rate in rates.items():
        if rate.impressions < min_impressions:
            continue
        others = Rate(total.clicks - rate.clicks, total.impressions - rate.impressions)
        standings.append(Standing(key, rate, others.impressions >= min_impressions and rate.low > others.high))
    return sorted(standings, key=lambda s: (-s.rate.low, s.key))


def rank_creatives(assets: Sequence[CreativeAsset], min_impressions: int) -> list[Standing]:
    return rank({str(a.id): [a] for a in measured(assets)}, min_impressions)


def rank_by(assets: Sequence[CreativeAsset], field: str, min_impressions: int) -> list[Standing]:
    """`field` of the brief: angle_key, hook_key, format_key or persona_key."""
    groups: dict[str, list[CreativeAsset]] = defaultdict(list)
    for asset in measured(assets):
        groups[getattr(asset.brief, field) or ""].append(asset)
    return rank(groups, min_impressions)


def winning_angles(assets: Sequence[CreativeAsset], min_impressions: int, at_most: int = 3) -> list[str]:
    """The clear winners, or the one in front if no angle is clearly ahead yet."""
    standings = rank_by(assets, "angle_key", min_impressions)
    return [s.key for s in standings if s.clear][:at_most] or [s.key for s in standings[:1]]
