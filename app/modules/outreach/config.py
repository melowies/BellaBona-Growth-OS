"""Typed access to config/outreach.yaml: steps, timing, limits and the texts of a draft. Each file outreach.<language>.yaml adds
the same texts in another language."""

from __future__ import annotations

import re
import string
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config_loader import OfferConfig, config_for_settings
from app.core.errors import ConfigurationError
from app.settings import Settings

FILE = "outreach.yaml"
CHANNELS = ("email", "linkedin")
PURPOSES = ("introduction", "value", "invitation")
Purpose = Literal["introduction", "value", "invitation"]
ALLOWED = frozenset({"company", "town", "value", "source", "according", "contact", "sender", "dishes", "price_min", "price_max"})


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Step(_M):
    purpose: Purpose
    label: str
    day: int = Field(ge=0)
    max_chars: int = Field(ge=100, le=5000)


class Channel(_M):
    label: str
    steps: list[Step] = Field(min_length=3, max_length=8)

    @model_validator(mode="after")
    def _complete(self) -> Channel:
        if [s.day for s in self.steps] != sorted({s.day for s in self.steps}):
            raise ValueError("every step needs a later day than the one before")
        if self.steps[0].purpose != "introduction" or self.steps[-1].purpose != "invitation" or "value" not in {s.purpose for s in self.steps}:
            raise ValueError("a sequence starts with an introduction, has a value-driven step and ends with an invitation")
        return self


class Persona(_M):
    cares_about: str
    subject: list[str] = Field(min_length=3, max_length=3)  # one per purpose
    intro: str
    value: str
    question: str
    short: str
    followup: str  # opens the value-driven email
    ask: str  # closes the value-driven LinkedIn message
    invite: str  # opens the invitation
    offer: list[str] = Field(min_length=2)
    prefers: list[str]


class FactText(_M):
    introduction: str
    value: str | None = None
    invitation: str | None = None
    short: str

    def of(self, channel: str, purpose: str) -> str:
        if purpose == "introduction":
            return self.short if channel == "linkedin" else self.introduction
        return (self.invitation if purpose == "invitation" else None) or self.value or self.introduction


class BySite(_M):
    own: str
    other: str


class Words(_M):
    """What code has to know about a language."""

    and_: str = Field(alias="and")
    and_long: str
    source: BySite
    according: BySite
    about: str
    more_than: str
    thousands: str
    decimal: str
    subject: str
    towns: dict[str, str]
    purposes: dict[Purpose, str]
    small_start: list[str]
    polite: list[str]
    endings: re.Pattern[str]
    informal: re.Pattern[str]
    our_side: re.Pattern[str]
    we_read: re.Pattern[str]
    check: Literal["capitals", "all"]

    @model_validator(mode="after")
    def _all_purposes(self) -> Words:
        if set(self.purposes) != set(PURPOSES):
            raise ValueError(f"words.purposes needs: {', '.join(PURPOSES)}")
        return self


class AI(_M):
    enabled: bool
    temperature: float = Field(ge=0, le=1)
    max_output_tokens: int = Field(ge=100, le=4000)
    max_sentence_chars: dict[str, int]
    allowed_nouns: list[str]
    forbidden: list[str]
    claims: dict[str, list[str]]
    task: str
    prompt: str
    system: str


class OutreachConfig(_M):
    version: str
    language: str = Field(pattern=r"^[a-z]{2}$")
    language_name: str
    words: Words
    sender: str
    max_day: int = Field(ge=1, le=365)
    channels: dict[str, Channel]
    default_persona: str
    offer_texts: dict[str, str]
    launch_cities: list[str]
    personas: dict[str, Persona]
    messages: dict[str, dict[Purpose, list[list[str]]]]
    texts: dict[str, str]
    fact_texts: dict[str, FactText]
    benefit_words: dict[str, str]
    max_benefits: dict[str, int]
    max_news_age_days: int = Field(gt=0)
    # Cited research that does not belong to the site of a company: website host, then the kinds of fact.
    excluded_research: dict[str, list[str]] = Field(default_factory=dict)
    ai: AI

    @model_validator(mode="after")
    def _parts_exist(self) -> OutreachConfig:
        if tuple(self.channels) != CHANNELS or set(self.messages) != set(CHANNELS):
            raise ValueError(f"exactly these channels are supported: {', '.join(CHANNELS)}")
        if self.default_persona not in self.personas:
            raise ValueError(f"default_persona '{self.default_persona}' has no texts")
        for channel, purposes in self.messages.items():
            if set(purposes) != set(PURPOSES):
                raise ValueError(f"{channel} needs a message for each of: {', '.join(PURPOSES)}")
            for part in (p for paragraphs in purposes.values() for paragraph in paragraphs for p in paragraph):
                kind, _, name = part.partition(":")
                known = {"offer": name in self.offer_texts, "text": name in self.texts, "persona_offer": name in ("0", "1")}
                if not known.get(kind, part in ("greeting", "personal", "closing", "closing_short", "persona_intro", "persona_value", "persona_question", "persona_short", "persona_followup", "persona_ask", "persona_invite")):
                    raise ValueError(f"unknown part '{part}' in the {channel} messages")
        for key, persona in self.personas.items():
            if missing := set(persona.offer) - set(self.offer_texts):
                raise ValueError(f"persona '{key}' uses unknown offer texts: {', '.join(sorted(missing))}")
        for text in self._texts():
            if unknown := {name for _, name, _, _ in string.Formatter().parse(text) if name is not None} - ALLOWED:
                raise ValueError(f"unknown placeholder {{{sorted(unknown)[0]}}} in: {text[:60]}")
        return self

    def _texts(self) -> Iterator[str]:
        yield from self.offer_texts.values()
        yield from self.texts.values()
        for p in self.personas.values():
            yield from (*p.subject, p.intro, p.value, p.question, p.short, p.followup, p.ask, p.invite)
        for f in self.fact_texts.values():
            yield from (t for t in (f.introduction, f.value, f.invitation, f.short) if t)


class PersonaTexts(_M):
    subject: list[str]
    intro: str
    value: str
    question: str
    short: str
    followup: str
    ask: str
    invite: str


class AITexts(_M):
    allowed_nouns: list[str]
    forbidden: list[str]
    claims: dict[str, list[str]]
    task: str
    prompt: str
    system: str


class Translation(_M):
    """Every text of outreach.yaml in another language. Nothing may be missing, so a draft never mixes two languages."""

    language: str
    language_name: str
    sender: str
    words: dict[str, Any]
    offer_texts: dict[str, str]
    personas: dict[str, PersonaTexts]
    texts: dict[str, str]
    fact_texts: dict[str, dict[str, str]]
    benefit_words: dict[str, str]
    ai: AITexts

    def over(self, base: dict[str, Any]) -> dict[str, Any]:
        mine = self.model_dump()
        for part in ("offer_texts", "personas", "texts", "fact_texts", "benefit_words"):
            if different := set(mine[part]) ^ set(base[part]):
                raise ValueError(f"{part} differs from {FILE}: {', '.join(sorted(different))}")
        return base | mine | {"personas": {k: v | mine["personas"][k] for k, v in base["personas"].items()}, "ai": base["ai"] | mine["ai"]}


def offer_values(offer: OfferConfig, words: Words) -> dict[str, str]:
    def price(amount: float) -> str:
        return f"{amount:.2f}".replace(".", words.decimal)

    return {"dishes": str(offer.weekly_menu_dishes), "price_min": price(offer.meal_price_min_eur), "price_max": price(offer.meal_price_max_eur)}


@lru_cache(maxsize=16)
def _load(path: str, translation: str | None = None) -> OutreachConfig:
    file = Path(path)
    if not file.is_file():
        raise ConfigurationError(f"Configuration file not found: {file}")
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
        if translation:
            file = Path(translation)
            data = Translation.model_validate(yaml.safe_load(file.read_text(encoding="utf-8"))).over(data)
        config = OutreachConfig.model_validate(data)
        if translation and file.name != f"outreach.{config.language}.yaml":
            raise ValueError(f"the file says its language is '{config.language}'")
        return config
    except Exception as exc:  # pydantic ValidationError or broken YAML
        raise ConfigurationError(f"Invalid configuration in {file.name}: {exc}") from exc


def load_outreach_configs(settings: Settings) -> dict[str, OutreachConfig]:
    """The configuration for each language. The first one is the default."""
    main = settings.resolved_config_dir / FILE
    configs = [_load(str(main)), *(_load(str(main), str(f)) for f in sorted(main.parent.glob("outreach.*.yaml")))]
    personas = {p.key for p in config_for_settings(settings).personas.personas}
    if missing := personas ^ set(configs[0].personas):
        raise ConfigurationError(f"{FILE} and personas.yaml name different personas: {', '.join(sorted(missing))}")
    return {c.language: c for c in configs}


def load_outreach_config(settings: Settings) -> OutreachConfig:
    return next(iter(load_outreach_configs(settings).values()))
