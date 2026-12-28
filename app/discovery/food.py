"""Which kind of food company is it? Production is industrial, food technology is technology, the rest needs a check.

A food word alone ("Lebensmittel") names the sector, not the activity. Only wording or tags that state production or
food technology decide an industry. Trade, or the bare sector, keeps the interim value `food_beverage` with low
confidence: incomplete evidence, which never confirms the industry criterion and never excludes a company.

All word lists are in config/discovery.yaml (`food`).
"""

from __future__ import annotations

from collections.abc import Iterable

from app.discovery.config import DiscoveryConfig
from app.discovery.matching import NameIndex

SECTOR = "food_beverage"
# These words are part of the stored reasons. Later evaluations recognise the kind of evidence by them.
PRODUCTION = "food production"
TECHNOLOGY = "food technology"
TRADE = "food trade, production not shown"
SECTOR_ONLY = "food sector, production not shown"
PRODUCTION_TAGS = frozenset({"brewery", "food", "food_processing", "bakery", "dairy", "distillery", "winery", "bottling"})

Scores = dict[str, list[str]]


def is_trade(text: str | None, cfg: DiscoveryConfig) -> str | None:
    return NameIndex(text).first_match(cfg.food.trade_words)


def register_label(label: str, scores: Scores, cfg: DiscoveryConfig) -> tuple[str, str] | None:
    """(kind, matched word) of a register's industry label, or None when the label is not about food."""
    trade = is_trade(label, cfg)
    hit = NameIndex(label).first_match(cfg.food.production_labels)
    if hit and not trade:
        return PRODUCTION, hit
    if set(scores) != {SECTOR}:
        return None
    return (TRADE, trade) if trade else (SECTOR_ONLY, scores[SECTOR][0])


def company_name(name: str, scores: Scores, cfg: DiscoveryConfig) -> tuple[str, str] | None:
    """(kind, matched word) of a name with a food word. "Fleischwarenfabrik" names food and manufacturing: production."""
    if SECTOR not in scores or set(scores) - {SECTOR, "industrial"}:
        return None
    index = NameIndex(name)
    hit = index.first_match(cfg.food.production_names) or index.first_match(cfg.food.production_with_food)
    if "industrial" in scores and not hit:
        return None  # "Lebensmittelchemie": two sectors and no producer, as ambiguous as any other tie
    trade = is_trade(name, cfg)
    if trade:
        return TRADE, trade
    return (PRODUCTION, hit) if hit else (SECTOR_ONLY, scores[SECTOR][0])


def website_scores(text: str, scores: Scores, cfg: DiscoveryConfig, *, food_company: bool = False) -> tuple[Scores, str]:
    """(industry scores with the food words resolved, kind of food evidence or "").

    A supplier that names the food industry as its customer is not a food company: its food words are dropped.
    `food_company` says that a source record already places the company in the food industry; process wording such as
    "biomanufacturing" is food technology only then.
    """
    index, rules = NameIndex(text), cfg.food
    out = {k: list(v) for k, v in scores.items()}
    sector = out.pop(SECTOR, [])
    if index.first_match(rules.supplier_terms):
        # The rest of such a text also lists customers ("sowie für Energieversorger"); only its own trade is kept.
        return ({k: v for k, v in out.items() if k in ("industrial", "technology")} if sector else out), ""
    tech = index.first_match(rules.technology_terms) or (
        index.first_match(rules.technology_process_terms) if food_company else None)
    if tech:
        out["technology"] = [tech, *out.get("technology", []), *sector]
        return out, TECHNOLOGY
    if not sector:
        return out, ""
    made = index.first_match(rules.production_words)
    if made:
        out["industrial"] = [*dict.fromkeys([made, *sector, *out.get("industrial", [])])]
        return out, PRODUCTION
    out[SECTOR] = sector
    return out, TRADE if index.first_match(rules.trade_words) else SECTOR_ONLY


def single_venue(text: str, cfg: DiscoveryConfig) -> tuple[str, str] | None:
    """Two independent signs that a website is the site of one restaurant or brewery inn: it takes table reservations
    and it describes its kitchen or taproom. Wording about several houses or about software rules it out."""
    index, rules = NameIndex(text), cfg.food.single_venue
    if index.first_match(rules.not_with):
        return None
    reservation, venue = index.first_match(rules.reservation), index.first_match(rules.venue)
    return (reservation, venue) if reservation and venue else None


def is_venue_label(categories: Iterable[str], cfg: DiscoveryConfig) -> str | None:
    """The register label that classes the item itself as one eating place ("Restaurant"), not as a company."""
    wanted = {" ".join(NameIndex(v).words) for v in cfg.food.venue_labels}
    return next((c for c in categories if " ".join(NameIndex(c).words) in wanted), None)


def says_food(reason: str | None) -> bool:
    """True when a stored verdict rests on evidence that the company is in the food industry."""
    return any(note in (reason or "") for note in (PRODUCTION, SECTOR_ONLY, TRADE))
