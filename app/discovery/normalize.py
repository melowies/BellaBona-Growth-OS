"""Normalisation helpers: German-aware names, domains, streets, postcodes and cities.

Comparison keys fold German characters (ä→ae, ö→oe, ü→ue, ß→ss) so "Königstraße" and
"Koenigstrasse" or umlaut and transliterated city spellings compare equal. Display values are never folded.
"""

from __future__ import annotations

from functools import lru_cache
import re
import unicodedata
from urllib.parse import urlsplit

DEFAULT_LEGAL_SUFFIXES = frozenset(
    "gmbh ag se kg kgaa ug mbh co ohg gbr eg ev partg mbb ltd inc llc sa bv nv plc "
    "haftungsbeschraenkt".split()
)
DEFAULT_CORPORATE_FORMS = frozenset(
    "gmbh ag se kg kgaa ug mbh ohg eg partg mbb ltd inc llc bv nv plc sa".split()
)

# Alternative spellings of a city (English exonyms, abbreviations) -> folded German key.
# Filled from config/discovery.yaml (city_aliases) when the discovery config is loaded.
CITY_ALIASES: dict[str, str] = {}


def set_city_aliases(aliases: dict[str, str]) -> None:
    CITY_ALIASES.clear()
    CITY_ALIASES.update({fold_german(k).strip(): fold_german(v).strip() for k, v in aliases.items()})
_GERMAN_FOLD = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"}
_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_POSTCODE = re.compile(r"(?<!\d)(\d{5})(?!\d)")


@lru_cache(maxsize=16_384)
def fold_german(value: str | None) -> str:
    """Lower-case, expand German umlauts/ß and strip any other diacritics."""
    if not value:
        return ""
    text = "".join(_GERMAN_FOLD.get(ch, ch) for ch in value)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower()


def tokens(value: str | None) -> list[str]:
    folded = fold_german(value).replace("&", " ")
    return [t for t in _NON_ALNUM.sub(" ", folded).split() if t]


def normalize_name(name: str | None, suffixes: frozenset[str] | set[str] | None = None) -> str:
    """Normalised company name without trailing legal-form suffixes (GmbH, AG, SE, GmbH & Co. KG, ...)."""
    suffix_set = suffixes if suffixes is not None else DEFAULT_LEGAL_SUFFIXES
    toks = tokens(name)
    trimmed = list(toks)
    while trimmed and trimmed[-1] in suffix_set:
        trimmed.pop()
    return " ".join(trimmed or toks)


def legal_form(name: str | None, forms: frozenset[str] | set[str] | None = None) -> str | None:
    form_set = forms if forms is not None else DEFAULT_CORPORATE_FORMS
    toks = tokens(name)
    found = [t for t in toks if t in form_set]
    if not found:
        return None
    if "kg" in found and "gmbh" in toks:
        return "GmbH & Co. KG"
    last = found[-1]
    return "KGaA" if last == "kgaa" else last.upper()


def name_similarity(a: str | None, b: str | None, suffixes: frozenset[str] | set[str] | None = None) -> float:
    """0..1 similarity of two company names after normalisation (Jaccard with a containment rule)."""
    na, nb = normalize_name(a, suffixes), normalize_name(b, suffixes)
    if not na or not nb:
        return 0.0
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return 1.0  # includes spacing variants ("Herzo Werke" / "HerzoWerke")
    ta, tb = set(na.split()), set(nb.split())
    inter = len(ta & tb)
    if not inter:
        return 0.0
    jaccard = inter / len(ta | tb)
    # Containment only counts for names with at least two tokens ("Bosch" must not equal "Bosch Rexroth").
    if min(len(ta), len(tb)) >= 2 and inter == min(len(ta), len(tb)):
        return max(jaccard, 0.9)
    return jaccard


def canonical_domain(url: str | None, blocked: frozenset[str] | set[str] | None = None) -> str | None:
    """Canonical host (lower case, no scheme/port/path/www). None for blocked aggregator hosts."""
    if not url:
        return None
    raw = url.strip()
    if not raw:
        return None
    if "//" not in raw:
        raw = "http://" + raw
    try:
        host = urlsplit(raw).hostname
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if "." not in host:
        return None
    if blocked and any(host == b or host.endswith("." + b) for b in blocked):
        return None
    return host


def registrable_domain(domain: str | None) -> str | None:
    """Approximate registrable domain (last two labels; three for common 2-level suffixes)."""
    if not domain:
        return None
    parts = domain.split(".")
    if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "gov", "ac"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def normalize_website(url: str | None) -> str | None:
    """Clean website URL with an explicit scheme, or None when it is not a usable URL."""
    if not url:
        return None
    raw = url.strip()
    if not raw or " " in raw:
        return None
    if "//" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname or "." not in parts.hostname:
        return None
    return raw


def normalize_postcode(value: str | None) -> str | None:
    """German 5-digit postcode, tolerating a 'D-' prefix or a trailing city name. None when absent or invalid."""
    if not value:
        return None
    match = _POSTCODE.search(str(value))
    return match.group(1) if match else None


def normalize_city(value: str | None) -> str:
    """Folded comparison key for a city; umlaut spellings and configured aliases map to one key."""
    folded = fold_german(value)
    folded = re.sub(r"\(.*?\)", " ", folded)
    folded = _NON_ALNUM.sub(" ", folded).strip()
    folded = re.sub(r"^(stadt|landkreis)\s+", "", folded)
    return CITY_ALIASES.get(folded, folded)


def normalize_street(street: str | None, housenumber: str | None = None) -> str:
    """Comparison key for a street + house number: 'Königstr. 12 a' -> 'koenigstrasse 12a'."""
    text = fold_german(f"{street or ''} {housenumber or ''}".strip())
    text = re.sub(r"(?<=[a-z])str\b\.?", "strasse", text)
    text = re.sub(r"\bstr\b\.?", "strasse", text)
    text = _NON_ALNUM.sub(" ", text).strip()
    text = re.sub(r"(\d+)\s+([a-z])\b", r"\1\2", text)
    return text


def display_street(street: str | None, housenumber: str | None = None) -> str | None:
    parts = [p.strip() for p in (street, housenumber) if p and p.strip()]
    return " ".join(parts) if parts else None


def split_street_and_number(line: str | None) -> tuple[str | None, str | None]:
    """'Königstraße 12a' -> ('Königstraße', '12a'). Unparseable input returns (line, None)."""
    if not line or not line.strip():
        return None, None
    text = line.strip().rstrip(",")
    match = re.search(r"\s(\d+\s*[a-zA-Z]?(?:\s*[-–/]\s*\d+\s*[a-zA-Z]?)?)$", text)
    if not match:
        return text, None
    return text[: match.start()].strip(), re.sub(r"\s+", "", match.group(1))


def address_key(
    street: str | None, postcode: str | None, city: str | None, housenumber: str | None = None
) -> str:
    return f"{normalize_street(street, housenumber)}|{normalize_postcode(postcode) or ''}|{normalize_city(city)}"


def has_complete_address(street: str | None, postcode: str | None, city: str | None) -> bool:
    return bool(street and street.strip() and normalize_postcode(postcode) and city and city.strip())


def slugify_city(name: str) -> str:
    return normalize_city(name).replace(" ", "-") or "city"


def looks_like_person_name(name: str | None, corporate_forms: frozenset[str] | set[str] | None = None) -> bool:
    """Heuristic: individuals and solo practices ('Dr. med. Anna Müller', 'RA Meier') are not companies."""
    if not name:
        return False
    forms = corporate_forms if corporate_forms is not None else DEFAULT_CORPORATE_FORMS
    if any(t in forms for t in tokens(name)):
        return False
    lowered = fold_german(name)
    return bool(
        re.match(
            r"^(dr|prof|dipl|rechtsanwalt|rechtsanwaeltin|steuerberater|steuerberaterin|ra|stb)\b", lowered
        )
    )


_TOWN_TAIL = re.compile(r"\s+(?:bei|an|am|im|in|ob|vor|unter|[abdi]\.)(?=\s|[A-ZÄÖÜ]).*$|\s*[(/,].*$")
_TAIL_WORDS = {"b", "bei", "an", "am", "a", "im", "in", "i", "ob", "vor", "unter", "d", "der"}


def _town_parts(town: str) -> tuple[str, str]:
    """("neustadt", "musterstadt") for "Neustadt b. Musterstadt"."""
    town = town.strip()
    head = _TOWN_TAIL.sub("", town)
    return " ".join(tokens(head)), " ".join(w for w in tokens(town[len(head):]) if w not in _TAIL_WORDS)


def same_town(a: str, b: str) -> bool:
    """Same place despite a suffix. "Neustadt" is "Neustadt b. Musterstadt", but "Musterstadt" is not, and neither is
    "Neustadt (Oder)"."""
    (head_a, tail_a), (head_b, tail_b) = _town_parts(a), _town_parts(b)
    if not head_a or head_a != head_b:
        return False
    return not (tail_a and tail_b) or tail_a.startswith(tail_b) or tail_b.startswith(tail_a)
