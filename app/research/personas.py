"""Which persona a job title stands for, by the table config/persona_titles.yaml. No title proves purchasing authority."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

import yaml

from app.core.errors import ConfigurationError
from app.settings import get_settings

TITLES_FILE = "persona_titles.yaml"
PERSONAS = ("office_workplace", "hr_benefits", "workplace_facility", "finance_controlling", "ceo_managing_director", "procurement")
ROLE_NOTE = "Role found in a public source. Whether this person decides about purchases is not confirmed."


def _words(text: str) -> str:
    """Lower case, "&" as a word of its own, and every other sign as a gap."""
    return " ".join(re.findall(r"[^\W_]+|&|\*", text.lower().replace("*in", "in").replace(":in", "in")))


def _pattern(phrase: str) -> re.Pattern[str]:
    words = [re.escape(w.rstrip("*")) + (r"[^\W_]*" if w.endswith("*") else "") for w in phrase.lower().split()]
    # "Leiter der Abteilung Personal", "Leitung des Einkaufs": a few small words may stand in between.
    return re.compile(r"(?<!\w)" + r" (?:(?:der|des|die|im|in|of|the|für|abteilung|bereich|bereichs|team) ){0,3}".join(words) + r"(?!\w)")


@lru_cache(maxsize=4)
def _load(path: str) -> tuple[tuple[int, str, re.Pattern[str]], ...]:
    file = Path(path)
    if not file.is_file():
        raise ConfigurationError(f"Configuration file not found: {file}")
    table = yaml.safe_load(file.read_text(encoding="utf-8"))
    if not isinstance(table, dict) or set(table) != set(PERSONAS):
        raise ConfigurationError(f"{file.name} must list titles for exactly these personas: {', '.join(PERSONAS)}")
    entries: list[tuple[int, str, re.Pattern[str]]] = []
    seen: dict[str, str] = {}
    for persona in PERSONAS:
        for phrase in table[persona] or ():
            if not isinstance(phrase, str) or not phrase.strip() or seen.setdefault(phrase, persona) != persona:
                raise ConfigurationError(f"{file.name}: \"{phrase}\" is empty or listed for two personas")
            entries.append((len(phrase.replace("*", "")), persona, _pattern(phrase)))
    return tuple(sorted(entries, key=lambda e: -e[0]))


def persona_of(title: str | None) -> str | None:
    if not title:
        return None
    words = _words(title[:200])
    for _, persona, pattern in _load(str(get_settings().resolved_config_dir / TITLES_FILE)):
        if pattern.search(words):
            return persona
    return None
