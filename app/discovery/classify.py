"""Relevance and industry classification (configuration-driven, German and English).

Two separate questions are answered here, each with a human-readable reason:

1. Is this record a target workplace at all? Customer-facing venues (cinemas, cafés, shops), public
   bodies, nonprofits and similar are excluded with a category and a reason. Exclusions are stored and
   can be restored by hand. A corporate entity is never excluded just because its industry operates
   venues: the venue is excluded, its corporate headquarters is not. Exclusion always rests on something
   the evidence says. A missing website, legal form or headcount leaves a record incomplete, not excluded.
2. Which industry is it? Evidence layers are combined in a fixed priority order: structured OpenStreetMap
   tags, then Wikidata industry labels, then name keywords (whole words only). Disagreement lowers the
   confidence and is flagged. Without sufficient evidence the industry stays "unknown": nothing is guessed.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from app.discovery import food
from app.discovery.config import DiscoveryConfig
from app.discovery.matching import NameIndex
from app.discovery.normalize import canonical_domain, fold_german, legal_form, looks_like_person_name, normalize_name
from app.discovery.types import Classification, RawCandidate

_LOGISTICS_INDUSTRIAL = {"warehouse", "logistics", "depot", "distribution", "cold_storage", "storage"}
_VENUE_INDUSTRIES = {"hospitality", "retail"}
_POI_KEYS = ("amenity", "shop", "tourism", "leisure")
_AREA_KEYS = ("building", "landuse")
_ADDRESS_NAME = re.compile(
    r"^[a-z ]*(?:strasse|str|weg|platz|allee|gasse|damm|deich|steg|stegel|ring|ufer) \d+ ?[a-z]?$"
)
LEGAL_FORM_NOTE = "legal form published with its official or operator name"
LAYER_LABELS = {1: "OpenStreetMap tags", 2: "Wikidata industry", 3: "company name", 4: "website metadata"}


@dataclass
class IndustryGuess:
    industry: str
    layer: int
    detail: str
    weak: bool = False


# ------------------------------------------------------------------------ keyword helpers
def industry_scores(text: str | None, cfg: DiscoveryConfig) -> dict[str, list[str]]:
    index = NameIndex(text)
    out: dict[str, list[str]] = {}
    for industry, keywords in cfg.industry_keywords.items():
        hits = index.all_matches(keywords)
        if hits:
            out[industry] = hits
    return out


def supported_industries(text: str | None, cfg: DiscoveryConfig, weak: list[str] | None = None) -> dict[str, list[str]]:
    """Keyword hits per industry. One `weak` word alone is no support; two different ones are."""
    def distinct(hits: list[str]) -> int:  # "gastro*" and "gastronomie*" can both hit the one word "Gastronomie"
        stems = {h.strip("*") for h in hits}
        return sum(not any(other != stem and other in stem for other in stems) for stem in stems)

    return {
        industry: hits for industry, hits in industry_scores(text, cfg).items()
        if set(hits) - set(weak or ()) or distinct(hits) >= 2
    }


def industry_from_text(
    text: str | None, cfg: DiscoveryConfig, *, weak: list[str] | None = None,
) -> tuple[str | None, str]:
    """(industry, detail) from free text. A tie between industries returns (None, why)."""
    return _best_industry(supported_industries(text, cfg, weak))


def _best_industry(scores: dict[str, list[str]]) -> tuple[str | None, str]:
    if not scores:
        return None, ""
    ranked = sorted(scores.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    best_industry, best_hits = ranked[0]
    if len(ranked) > 1 and len(ranked[1][1]) == len(best_hits):
        names = ", ".join(f"{k} ({', '.join(v)})" for k, v in ranked[:2])
        return None, f"ambiguous keywords: {names}"
    return best_industry, "keyword " + ", ".join(f"'{h}'" for h in best_hits[:3])


def website_industries(meta_text: str, cfg: DiscoveryConfig, *, food_company: bool = False) -> tuple[dict[str, list[str]], str]:
    """(industries a website's title and description support, kind of food evidence or ""). Marketing words are no support."""
    text = html.unescape(meta_text)
    return food.website_scores(text, supported_industries(text, cfg, cfg.website_weak_keywords), cfg, food_company=food_company)


def industry_from_website(meta_text: str, cfg: DiscoveryConfig, *, food_company: bool = False) -> tuple[str | None, str]:
    """The one industry named by a website's title and description, with the words that name it."""
    scores, kind = website_industries(meta_text, cfg, food_company=food_company)
    industry, detail = _best_industry(scores)
    resolved = {food.PRODUCTION: "industrial", food.TECHNOLOGY: "technology"}.get(kind, food.SECTOR)
    return industry, f"{kind}, {detail}" if kind and industry == resolved else detail


def venue_from_website(meta_text: str, cfg: DiscoveryConfig) -> tuple[str, str] | None:
    """(category key, reason) when a website describes itself as a customer-facing venue."""
    index = NameIndex(html.unescape(meta_text))
    for category in cfg.exclusion_categories:
        hit = index.first_match(category.site_terms)
        if hit:
            return category.key, f"{category.reason} (official website says '{hit.strip('*')}')"
    return None


# ------------------------------------------------------------------------ tag helpers
def _tag_matches(tags: dict[str, str], rules: dict[str, list[str]]) -> str | None:
    for key, values in rules.items():
        value = tags.get(key)
        if not value:
            continue
        if "*" in values or value in values:
            return f"{key}={value}"
    return None


def published_legal_form(candidate: RawCandidate, cfg: DiscoveryConfig) -> str | None:
    """Legal form in the record's name, or in its official or operator name when that names the same company."""
    forms, suffixes = set(cfg.corporate_forms), set(cfg.legal_suffixes)
    own = set(normalize_name(candidate.name, suffixes).split())
    for text in (candidate.name, candidate.legal_name, candidate.tags.get("operator")):
        form = legal_form(text, forms)
        if form and own <= set(normalize_name(text, suffixes).split()):
            return form
    return None


def is_corporate_entity(candidate: RawCandidate, cfg: DiscoveryConfig) -> bool:
    """A company (legal form, or a Wikidata company record) rather than a customer-facing establishment."""
    tags = candidate.tags
    if any(tags.get(k) for k in _POI_KEYS):
        return False
    if candidate.source == "wikidata":
        return True
    return published_legal_form(candidate, cfg) is not None


def _excluded(
    candidate: RawCandidate, cfg: DiscoveryConfig, key: str, reason: str, *, persist: bool = True, detail: str = "",
) -> Classification:
    category = cfg.category(key)
    label = category.label if category else key.replace("_", " ")
    text = reason + (f" ({detail})" if detail else "")
    return Classification(
        industry="unknown", business_category=_category_label(candidate), confidence="low", excluded=True,
        exclusion_reason=text, persist_when_excluded=persist, exclusion_category=key,
        signals=[label], reason="Excluded before industry classification",
    )


def check_exclusion(candidate: RawCandidate, cfg: DiscoveryConfig, corporate: bool) -> Classification | None:
    tags = candidate.tags
    index = NameIndex(candidate.name)
    form = published_legal_form(candidate, cfg)
    # 1. Not an entity (parking, ATM, bench): counted as irrelevant, never stored.
    non_entity = cfg.non_entity
    hit = _tag_matches(tags, non_entity.osm)
    if hit:
        return _excluded(candidate, cfg, "non_entity", "Not a business entity (street furniture, parking or ATM)", persist=False, detail=hit)
    name_hit = index.first_match(non_entity.names)
    if name_hit and not corporate:
        return _excluded(candidate, cfg, "non_entity", "Not a business entity (parking or ATM)", persist=False, detail=f"name '{name_hit}'")
    if not any(ch.isalpha() for ch in candidate.name):
        return _excluded(candidate, cfg, "insufficient_identity", "Insufficient identity: the name is only a number (building or hall label)")
    domain = canonical_domain(candidate.website)
    if domain and form is None:
        # The most specific listed domain wins (geoportal.bayern.de before bayern.de).
        hits = [d for d in cfg.excluded_domains if domain == d or domain.endswith("." + d)]
        category = cfg.category(cfg.excluded_domains[max(hits, key=len)]) if hits else None
        if category:
            return _excluded(candidate, cfg, category.key, category.reason, detail=f"website {domain}")
    # A Wikidata item is only treated as the operator of a venue when something beyond its name says so.
    operator = corporate and (
        candidate.source != "wikidata" or bool(candidate.employees) or bool(candidate.categories)
        or form is not None
    )
    commercial = form is not None and not index.matches("gemeinnuetzig*")
    company_fact = form is not None or bool(candidate.employees)
    venue_label = None if company_fact else food.is_venue_label(candidate.categories, cfg)
    if venue_label:
        venue = cfg.category("restaurant_cafe_bar")
        return _excluded(candidate, cfg, venue.key, venue.reason, detail=f"register type '{venue_label}'")
    # That a brewery inn brews does not make it the head office of a restaurant operator.
    only_food = bool(candidate.categories) and all(
        food.register_label(c, industry_scores(c, cfg), cfg) for c in candidate.categories)
    # 2. Reviewable categories: venues, institutions, residential, dissolved.
    for category in cfg.exclusion_categories:
        if category.legal_form_override and commercial:
            continue
        tag_hit = _tag_matches(tags, category.osm)
        if tag_hit:
            return _excluded(candidate, cfg, category.key, category.reason, detail=f"OpenStreetMap {tag_hit}")
        name_hit = index.first_match(category.names)
        if name_hit and category.key == "retail_store" and tags.get("industrial") in food.PRODUCTION_TAGS:
            continue  # a mapped production bakery is not a shop, whatever its name
        runs_venues = operator and not (category.key == "restaurant_cafe_bar" and only_food and not company_fact)
        if name_hit and not (category.corporate_override and runs_venues):
            return _excluded(candidate, cfg, category.key, category.reason, detail=f"name contains '{name_hit}'")
    office = tags.get("office", "")
    if office in cfg.osm_other_excluded_office:
        return _excluded(candidate, cfg, "other_office", f"Office type '{office.replace('_', ' ')}' is not a target workplace")
    place = _place_name(candidate, cfg, index, form)
    if place:
        return _excluded(candidate, cfg, "place_or_building", _place_reason(cfg), detail=place)
    return None


def _place_reason(cfg: DiscoveryConfig) -> str:
    category = cfg.category("place_or_building")
    return category.reason if category else "The source describes a place or building"


def _place_name(candidate: RawCandidate, cfg: DiscoveryConfig, index: NameIndex, form: str | None) -> str | None:
    """Why a bare register item is a place: it states no company fact and is named like a place or building."""
    if (
        candidate.source != "wikidata" or form or candidate.website or candidate.employees or candidate.categories
        or candidate.coord_precision == "place"  # it has a headquarters, so it is an organisation
    ):
        return None
    if _ADDRESS_NAME.match(" ".join(index.words)):
        return "its name is a street address"
    hit = index.first_match(cfg.place_names.anywhere)
    if hit is None:
        bare = NameIndex(re.sub(r"\(.*?\)", " ", candidate.name))
        hit = bare.first_match(cfg.place_names.single_word) if len(bare.words) == 1 else None
    return f"place name '{hit.strip('*')}'" if hit else None


def _building_company(candidate: RawCandidate, cfg: DiscoveryConfig, index: NameIndex) -> str | None:
    """What shows that a company is in a mapped building, in words. None when the record only describes the building."""
    tags, rules = candidate.tags, cfg.building_company
    if any(tags.get(k) for k in rules.facility_tags):
        return None
    for label, text in (("operator", tags.get("operator")), ("official name", candidate.legal_name), ("official name", tags.get("long_name"))):
        if legal_form(text, set(cfg.corporate_forms)) and not NameIndex(text).matches("gemeinnuetzig*"):
            return f"{label} '{text}'"
    contact = next((k for k in ("phone", "email", "fax") if tags.get(k) or tags.get(f"contact:{k}")), None)
    if contact:
        return f"published {contact} contact"
    hit = index.first_match(rules.names)
    return f"name states '{hit.strip('*')}'" if hit else None


# ------------------------------------------------------------------------ industry layers
def _structured_guess(candidate: RawCandidate, cfg: DiscoveryConfig) -> IndustryGuess | None:
    tags = candidate.tags
    industrial = tags.get("industrial", "")
    office = tags.get("office", "")
    if industrial in food.PRODUCTION_TAGS:
        return IndustryGuess("industrial", 1, f"OpenStreetMap industrial={industrial} ({food.PRODUCTION})")
    if industrial in _LOGISTICS_INDUSTRIAL:
        return IndustryGuess("logistics", 1, f"OpenStreetMap industrial={industrial}")
    if tags.get("man_made") == "works" or candidate.place_type in {"works", "industrial_site"}:
        return IndustryGuess("industrial", 1, "OpenStreetMap works / production site")
    if industrial:
        return IndustryGuess("industrial", 1, f"OpenStreetMap industrial={industrial}")
    if office and cfg.osm_office_industry.get(office):
        return IndustryGuess(cfg.osm_office_industry[office], 1, f"OpenStreetMap office={office}")
    craft = tags.get("craft", "")
    if cfg.osm_craft_industry.get(craft):
        return IndustryGuess(cfg.osm_craft_industry[craft], 1, f"OpenStreetMap craft={craft}")
    if tags.get("landuse") == "industrial" or tags.get("building") == "industrial":
        return IndustryGuess("industrial", 1, "OpenStreetMap industrial land use (weak evidence)", weak=True)
    return None


def _food_guess(layer: int, source: str, found: tuple[str, str], *, weak: bool = False) -> IndustryGuess:
    kind, word = found
    made = kind == food.PRODUCTION
    return IndustryGuess("industrial" if made else food.SECTOR, layer, f"{source} ({kind}, keyword '{word}')", weak=weak or not made)


def _resolve_food(candidate: RawCandidate, guesses: list[IndustryGuess]) -> list[IndustryGuess]:
    """A bare food word never outranks real evidence of an industry, and trade never becomes production by its location."""
    open_food = [g for g in guesses if g.industry == food.SECTOR]
    others = [g for g in guesses if g.industry != food.SECTOR]
    if not open_food or any(g.industry not in ("industrial", "manufacturing") for g in others):
        return guesses
    produces = candidate.tags.get("man_made") == "works" or bool(candidate.tags.get("industrial"))
    if any(food.TRADE in g.detail for g in open_food) and not produces:
        others = [g for g in others if g.layer != 1]  # an industrial area says where the trader is, not what it does
    if not others:
        return open_food
    makes = produces or any(food.PRODUCTION in g.detail for g in others)
    return others + [g for g in open_food if makes and food.SECTOR_ONLY in g.detail]  # a food word supports production


def infer_industry(candidate: RawCandidate, cfg: DiscoveryConfig, corporate: bool) -> tuple[str, str, str, bool]:
    """(industry, confidence, reason, conflict) from the evidence layers."""
    guesses: list[IndustryGuess] = []
    notes: list[str] = []
    structured = _structured_guess(candidate, cfg)
    if structured:
        guesses.append(structured)
    open_label: IndustryGuess | None = None
    for label in candidate.categories:
        found = food.register_label(label, industry_scores(label, cfg), cfg)
        if found:
            guess = _food_guess(2, f"Wikidata industry '{label}'", found)
            if guess.industry == food.SECTOR:
                open_label = open_label or guess  # a later label may still name production
                continue
            guesses.append(guess)
            break
        if open_label:
            continue
        industry, detail = industry_from_text(label, cfg)
        if industry:
            guesses.append(IndustryGuess(industry, 2, f"Wikidata industry '{label}' ({detail})"))
            break
        if detail:
            notes.append(f"Wikidata industry '{label}': {detail}")
    if open_label and not any(g.layer == 2 for g in guesses):
        guesses.append(open_label)
    industry, detail = industry_from_text(candidate.name, cfg)
    found = food.company_name(candidate.name, industry_scores(candidate.name, cfg), cfg)
    if found:
        # A name nobody else says anything about is weak: it can be a former brewery or a building.
        known = corporate and bool(published_legal_form(candidate, cfg) or candidate.website or candidate.categories or candidate.employees)
        guesses.append(_food_guess(3, "company name", found, weak=not known))
    elif industry:
        guesses.append(IndustryGuess(industry, 3, f"company name ({detail})"))
    elif detail:
        notes.append(f"company name: {detail}")
    if not guesses:
        why = "; ".join(notes) or "no OpenStreetMap, Wikidata or name evidence for any industry"
        return "unknown", "low", f"Not classified: {why}", False
    guesses = _resolve_food(candidate, guesses)
    if any(g.industry != food.SECTOR for g in guesses):
        guesses.sort(key=lambda g: (g.industry == food.SECTOR, g.layer))
    top = guesses[0]
    top_group = cfg.group_of_industry(top.industry)
    # Evidence for a sibling industry of the same group (technology / IT services) supports, not contradicts.
    agree = [g for g in guesses[1:] if g.industry == top.industry or (top_group and cfg.group_of_industry(g.industry) == top_group)]
    disagree = [g for g in guesses[1:] if g not in agree]
    if disagree:
        other = "; ".join(f"{LAYER_LABELS[g.layer]} says {g.industry} ({g.detail})" for g in disagree)
        return top.industry, "low", f"Conflicting evidence: {LAYER_LABELS[top.layer]} says {top.industry} ({top.detail}); {other}", True
    weak = top.weak
    if agree:
        confidence = "high"
        reason = f"{top.detail}; confirmed by " + ", ".join(LAYER_LABELS[g.layer] for g in agree)
    elif top.layer == 1 and not weak:
        confidence, reason = "medium", top.detail
    elif top.layer == 2:
        confidence, reason = "medium", top.detail
    else:
        confidence = "medium" if corporate else "low"
        reason = top.detail + ("" if corporate else "; no corporate legal form")
    if weak:
        confidence = "low"
        reason = top.detail
    return top.industry, confidence, reason, False


# ------------------------------------------------------------------------ main entry
def classify(candidate: RawCandidate, cfg: DiscoveryConfig) -> Classification:
    tags = candidate.tags
    name = candidate.name
    corporate_form = published_legal_form(candidate, cfg) is not None
    corporate = is_corporate_entity(candidate, cfg)
    office = tags.get("office", "")

    excluded = check_exclusion(candidate, cfg, corporate)
    if excluded is not None:
        return excluded

    index = NameIndex(name)
    individual_hint = index.first_match(cfg.individual_hints)
    if not corporate_form and (looks_like_person_name(name, set(cfg.corporate_forms)) or individual_hint):
        return _excluded(candidate, cfg, "individual", "Individual or freelancer, not a company")

    industry, confidence, reason, conflict = infer_industry(candidate, cfg, corporate_form or corporate)

    keep = office in cfg.osm_small_practice_keep_with_website and bool(candidate.website)
    if office in cfg.osm_small_practice_office and not corporate_form and not candidate.employees and not keep:
        hint = office if office in cfg.osm_single_professional_office else index.first_match(cfg.small_practice_hints)
        if hint:
            return _excluded(candidate, cfg, "small_practice", "Small practice, single professional or local agency", detail=f"'{hint.strip('*')}'")
    if not corporate_form and not candidate.website and industry == "unknown" and candidate.employees is None:
        area = next((f"{k}={tags[k]}" for k in _AREA_KEYS if tags.get(k)), None)
        evidence = _building_company(candidate, cfg, index) if area and not office else None
        if area and not office and evidence is None:
            return _excluded(candidate, cfg, "place_or_building", _place_reason(cfg), detail=f"OpenStreetMap {area}")
        if candidate.source != "wikidata":
            reason = f"{reason}; identity incomplete: no legal form or website published"
        if evidence:
            reason = f"{reason}; mapped as a building, company evidence: {evidence}"

    if corporate_form and legal_form(name, set(cfg.corporate_forms)) is None:
        reason = f"{reason}; {LEGAL_FORM_NOTE}"
    signals: list[str] = []
    if corporate_form:
        signals.append("corporate legal form")
    if candidate.website:
        signals.append("website published")
    group_priority = {i for g in cfg.industry_groups if g.priority for i in g.industries}
    score = 10
    score += 25 if industry in group_priority else 0
    score += 15 if corporate_form else 0
    score += 10 if candidate.website else 0
    score += 10 if (tags.get("man_made") == "works" or candidate.place_type in {"works", "industrial_site"}) else 0
    score += 10 if office in {"company", "it", "software", "insurance", "financial", "research", "telecommunication"} else 0
    score += 15 if candidate.employees else 0
    score += 5 if candidate.extra.get("headquarters") else 0
    if conflict:
        score -= 10
    return Classification(
        industry=industry, business_category=_category_label(candidate), confidence=confidence, signals=signals,
        reason=reason, conflict=conflict, corporate_entity=corporate, relevance=max(0, min(100, score)),
    )


def is_venue_industry(industry: str) -> bool:
    return industry in _VENUE_INDUSTRIES


def _category_label(candidate: RawCandidate) -> str:
    tags = candidate.tags
    if tags.get("office"):
        return f"Office: {tags['office'].replace('_', ' ')}"
    if tags.get("man_made") == "works":
        return "Works / production site"
    if tags.get("industrial"):
        return f"Industrial: {tags['industrial'].replace('_', ' ')}"
    if tags.get("landuse") == "industrial":
        return "Industrial area"
    for key in ("amenity", "shop", "tourism", "leisure", "historic"):
        if tags.get(key):
            return f"{key.title()}: {tags[key].replace('_', ' ')}"
    if tags.get("building"):
        return f"Building: {tags['building'].replace('_', ' ')}"
    if candidate.categories:
        return "; ".join(candidate.categories[:3])
    return "Company"


__all__ = ["classify", "industry_from_text", "infer_industry", "is_venue_industry", "fold_german"]
