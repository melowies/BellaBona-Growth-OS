"""Typed access to config/voice.yaml and config/voice.en.yaml. Every text is checked when it is loaded, so that no call stops at a missing word."""

from __future__ import annotations

import re
import string
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.config_loader import OfferConfig
from app.core.errors import ConfigurationError
from app.settings import Settings

FILES = {"de": "voice.yaml", "en": "voice.en.yaml"}
LANGUAGES = {"de": "German", "en": "English"}
DEFAULT = "de"
STEPS = ("consent", "lunch", "people", "rough", "size", "company", "offer", "when", "confirm", "callback")
CLOSINGS = ("booked", "callback", "refused", "no_consent", "unqualified", "unclear", "voicemail")
# Objections that name what is wrong, in the order they are looked for. They win over the plain "we have a canteen".
SPECIFIC = ("canteen_price", "quality", "variety", "closed_days", "diets", "hybrid", "effort", "satisfied")
OBJECTIONS = (*SPECIFIC, "canteen", "price")
INTENTS = ("refusal", "callback", "repeat", "identity", *OBJECTIONS)
WORDS = ("agree", "yes", "no", "tasting", "demo", "question", "availability", "no_recording", "no_contact", "price_range",
         "lunch", "ack_own", "ack_order", "ack_out", "ack_provider", "dont_know", "no_company", "more", "fewer",
         "voicemail", "hold", "back", "told", "sceptic", "hesitant", "decline", "wrong_contact", "referral", "approval", "send_info", "existing", "soft_no", "no_appointment", "morning", "afternoon", "any_time")
PHRASES = ("start", "ack", "ack_own", "ack_order", "ack_out", "noted", "noted_yes", "noted_price", "thanks_people", "which_time", "which_day", "bad_time", "unclear", "no_answer_known", "slots", "not_recorded",
           "ack_provider", "no_answer_again", "which_slot", "hold", "back", "sorry", "sceptic", "hesitant", "offer_help", "wrong_contact", "send_info", "sceptic_again", "approval", "noted_contact", "noted_canteen_no", "consent_easy", "existing")
FIELDS = frozenset({"dishes", "price_min", "price_max", "slot_1", "slot_2", "appointment", "day", "time", "first_hour", "last_hour", "people", "minimum"})


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Booking(_M):
    first_hour: int = Field(ge=0, le=23)
    last_hour: int = Field(ge=1, le=23)
    days_ahead: int = Field(ge=1)
    max_days_ahead: int = Field(ge=7)
    proposals: list[tuple[int, int]] = Field(min_length=2, max_length=2)
    closed_days: list[str]

    @model_validator(mode="after")
    def _open(self) -> Booking:
        if any(not (0 <= day <= 4 and self.first_hour <= hour <= self.last_hour) for day, hour in self.proposals):
            raise ValueError("a proposed appointment lies outside the opening hours")
        return self


class Ai(_M):
    enabled: bool  # false: no model at all, not even for the summary after a call
    in_call: bool  # whether the model may read what the rules did not understand, while somebody waits
    timeout_seconds: float = Field(gt=0, le=10)  # in the call; after it the rules answer
    background_seconds: float = Field(gt=0, le=180)  # loading the model and writing the summary
    max_output_tokens: int = Field(ge=40, le=600)
    max_answer_chars: int = Field(ge=80, le=600)
    system: str
    label_system: str
    prompt: str
    about_company: str
    allowed_words: list[str]


class VoiceConfig(_M):
    language: str
    steps: dict[str, str]
    again: dict[str, str]
    phrases: dict[str, str]
    close: dict[str, str]
    answers: dict[str, str]
    appointment_names: dict[str, str]
    booking: Booking
    rules: dict[str, re.Pattern[str]]
    answer_words: dict[str, re.Pattern[str]]
    topics: dict[str, re.Pattern[str]]  # questions with a prepared answer, the first match wins
    ai: Ai

    @field_validator("rules", "answer_words", "topics", mode="before")
    @classmethod
    def _patterns(cls, value: dict[str, str]) -> dict[str, re.Pattern[str]]:
        return {k: re.compile(v, re.IGNORECASE) for k, v in value.items()}

    @model_validator(mode="after")
    def _complete(self) -> VoiceConfig:
        for name, wanted in (("steps", STEPS), ("close", CLOSINGS), ("rules", INTENTS), ("answer_words", WORDS), ("phrases", PHRASES),
                             ("answers", (*OBJECTIONS, *(f"{o}_again" for o in OBJECTIONS), "identity", "price_range")), ("appointment_names", ("tasting", "demo"))):
            if missing := set(wanted) - set(getattr(self, name)):
                raise ValueError(f"{name} lacks {', '.join(sorted(missing))}")
        for texts in (self.steps, self.again, self.phrases, self.close, self.answers):
            for key, text in texts.items():
                if unknown := {f for _, f, _, _ in string.Formatter().parse(text) if f is not None} - FIELDS:
                    raise ValueError(f"the text '{key}' uses unknown fields: {', '.join(sorted(unknown))}")
        if unknown := set(self.topics) - set(self.answers):
            raise ValueError(f"topics without an answer: {', '.join(sorted(unknown))}")
        return self


def spoken_price(value: float, euro: str = "Euro") -> str:
    euros, cents = divmod(round(value * 100), 100)
    return f"{euros} {euro} {cents:02d}" if cents else f"{euros} {euro}"


def offer_words(offer: OfferConfig, language: str = DEFAULT) -> dict[str, str]:
    euro = "euros" if language == "en" else "Euro"
    return {"dishes": str(offer.weekly_menu_dishes), "price_min": spoken_price(float(offer.meal_price_min_eur), euro), "price_max": spoken_price(float(offer.meal_price_max_eur), euro)}


@lru_cache(maxsize=8)
def _load(path: Path, main: Path, changed: tuple[int, int]) -> VoiceConfig:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if path != main:  # opening hours and closed days are the same in every language
            data = data | {"booking": yaml.safe_load(main.read_text(encoding="utf-8"))["booking"]}
        return VoiceConfig.model_validate(data)
    except (OSError, KeyError, TypeError, yaml.YAMLError, ValidationError, re.error) as exc:
        raise ConfigurationError(f"{path.name} is not valid: {exc}") from exc


def load_voice_config(settings: Settings, language: str = DEFAULT) -> VoiceConfig:
    """Read again after every change of the file, so that a call step can be changed without a restart."""
    path, main = (settings.resolved_config_dir / FILES[k] for k in (language, DEFAULT))
    try:
        return _load(path, main, (path.stat().st_mtime_ns, main.stat().st_mtime_ns))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"{path.name} is missing") from exc
