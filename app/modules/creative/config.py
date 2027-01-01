"""config/creative.yaml: angles, hooks, formats, sizes and the only statements a creative may make about the offer.

The file is German. creative.<language>.yaml holds the same texts in another language and nothing else.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from pydantic import Field, ValidationError, model_validator

from app.core.config_loader import ConfigModel, OfferConfig, _read_yaml_file, config_for_settings
from app.core.errors import ConfigurationError, InvalidRequestError, NotFoundError
from app.settings import Settings

CREATIVE_FILE = "creative.yaml"
LANGUAGES = ("de", "en")
FACTS_PER_CREATIVE = 3


class Limits(ConfigModel):
    headline: int = Field(gt=0)
    subline: int = Field(gt=0)
    primary_text: int = Field(gt=0)
    ad_headline: int = Field(gt=0)


class Fact(ConfigModel):
    key: str
    title: str
    text: str


class Hook(ConfigModel):
    key: str
    label: str
    first: Literal["text", "art", "number", "split"] = "text"  # layout of a single picture
    instruction: str


class ChatLine(ConfigModel):
    who: str
    text: str = Field(max_length=70)


class Angle(ConfigModel):
    key: str
    label: str
    character: str
    scenario: str
    art: str
    theme: Literal["blush", "ivory", "pink", "rose", "burgundy"] = "blush"
    fictional: bool
    headlines: dict[str, str]
    facts: list[str] = Field(min_length=FACTS_PER_CREATIVE, max_length=FACTS_PER_CREATIVE)
    primary_text: str
    # The moment and the turn of the story, for the video and the carousel.
    story: list[Annotated[str, Field(max_length=90)]] = Field(min_length=2, max_length=2)
    # Personas this angle fits best. Empty: any persona.
    personas: list[str] = []
    # The invented office chat that opens the chat story.
    chat: list[ChatLine] = Field(min_length=3, max_length=4)


class Output(ConfigModel):
    name: str = Field(pattern=r"^[a-z_]+$")
    kind: Literal["image", "cards", "pdf", "video", "cover"]
    width: int = Field(gt=0, le=4096)
    height: int = Field(gt=0, le=4096)
    max_mb: float = Field(gt=0)
    min_kb: float = Field(default=0, ge=0)
    networks: list[str]


class Format(ConfigModel):
    key: str
    label: str
    template: Literal["static_image", "carousel", "short_video", "chat_story"]
    cover_at: float = Field(default=0.2, ge=0, le=1)  # part of a video shown on its cover
    outputs: list[Output] = Field(min_length=1)


class SpecificationSource(ConfigModel):
    network: str
    topic: str
    url: str


class Winner(ConfigModel):
    min_impressions: int = Field(gt=0)


class Specifications(ConfigModel):
    checked_on: date
    sources: list[SpecificationSource]


Entry = TypeVar("Entry", Angle, Hook, Format, Fact)


class CreativeConfig(ConfigModel):
    version: str
    language: str = "de"
    cta: str
    fiction_label: str
    chat_title: str
    fps: int = Field(gt=0, le=60)
    video_seconds: float = Field(ge=3, le=30)
    model_timeout_seconds: float = Field(gt=0)
    model_retries: int = Field(ge=0, le=5)
    winner: Winner
    limits: Limits
    ad_headline: str
    facts: list[Fact]
    persona_lines: dict[str, str]
    hooks: list[Hook] = Field(min_length=1)
    angles: list[Angle] = Field(min_length=1)
    formats: list[Format] = Field(min_length=1)
    specifications: Specifications

    @model_validator(mode="after")
    def _validate_references(self) -> CreativeConfig:
        for name in ("facts", "hooks", "angles", "formats"):
            keys = [entry.key for entry in getattr(self, name)]
            if len(set(keys)) != len(keys):
                raise ValueError(f"Keys in {name} must be unique")
        if "default" not in self.persona_lines:
            raise ValueError("persona_lines needs a default")
        facts, hooks = {f.key for f in self.facts}, {h.key for h in self.hooks}
        for angle in self.angles:
            if unknown := set(angle.facts) - facts:
                raise ValueError(f"Angle '{angle.key}' uses unknown facts: {', '.join(sorted(unknown))}")
            if missing := hooks - set(angle.headlines):
                raise ValueError(f"Angle '{angle.key}' has no headline for: {', '.join(sorted(missing))}")
        return self

    def angle(self, key: str) -> Angle:
        return _find(self.angles, key, "angle")

    def hook(self, key: str) -> Hook:
        return _find(self.hooks, key, "hook")

    def format(self, key: str) -> Format:
        return _find(self.formats, key, "format")

    def fact(self, key: str) -> Fact:
        return _find(self.facts, key, "fact")

    def persona_line(self, persona_key: str) -> str:
        return self.persona_lines.get(persona_key, self.persona_lines["default"])


def _find(entries: list[Entry], key: str, kind: str) -> Entry:
    for entry in entries:
        if entry.key == key:
            return entry
    raise NotFoundError(f"Unknown {kind} '{key}'")


def _euro(value: float, language: str) -> str:
    return f"{value:.2f}".replace(".", ",") if language == "de" else f"{value:.2f}"


def _fill(value: object, numbers: dict[str, str]) -> object:
    if isinstance(value, str):
        for name, number in numbers.items():
            value = value.replace("{" + name + "}", number)
        return value
    if isinstance(value, dict):
        return {key: _fill(item, numbers) for key, item in value.items()}
    return [_fill(item, numbers) for item in value] if isinstance(value, list) else value


def with_offer(config: CreativeConfig, offer: OfferConfig) -> CreativeConfig:
    """The same configuration with the numbers of the offer in its texts. Every prepared text must fit its limit."""
    numbers = {"price_min": _euro(offer.meal_price_min_eur, config.language), "price_max": _euro(offer.meal_price_max_eur, config.language),
               "dishes": str(offer.weekly_menu_dishes)}
    filled = CreativeConfig.model_validate(_fill(config.model_dump(), numbers))
    limits = filled.limits
    texts = [("ad_headline", filled.ad_headline, limits.ad_headline)]
    texts += [(f"persona_lines.{key}", line, limits.subline) for key, line in filled.persona_lines.items()]
    for angle in filled.angles:
        texts.append((f"{angle.key}.primary_text", angle.primary_text, limits.primary_text))
        texts += [(f"{angle.key}.{hook}", text, limits.headline) for hook, text in angle.headlines.items()]
    if too_long := [f"{name} ({len(text)} of {limit})" for name, text, limit in texts if len(text) > limit]:
        raise ConfigurationError(f"Texts in {CREATIVE_FILE} are too long: {', '.join(too_long)}")
    return filled


def _merge(base: Any, texts: Any) -> Any:
    """`texts` over `base`. Entries of a list belong together if they have the same key."""
    if isinstance(base, dict) and isinstance(texts, dict):
        return {**base, **{key: _merge(base.get(key), value) for key, value in texts.items()}}
    if isinstance(base, list) and isinstance(texts, list) and all(isinstance(e, dict) and "key" in e for e in base):
        own = {entry["key"]: entry for entry in texts}
        if unknown := set(own) - {entry["key"] for entry in base}:
            raise ConfigurationError(f"Translated entries without an original: {', '.join(sorted(unknown))}")
        return [_merge(entry, own.get(entry["key"], {})) for entry in base]
    return texts


@lru_cache(maxsize=8)
def _load_cached(paths: tuple[str, ...], _modified: tuple[float, ...]) -> CreativeConfig:
    data: Any = {}
    for path in paths:
        data = _merge(data, _read_yaml_file(Path(path)))
    try:
        return CreativeConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigurationError(f"Invalid configuration in {Path(paths[-1]).name}: {exc}") from exc


def load_creative_config(settings: Settings, language: str = "de") -> CreativeConfig:
    """Read again when a file changed, so a new angle works without a restart."""
    if language not in LANGUAGES:
        raise InvalidRequestError(f"Creatives are available in: {', '.join(LANGUAGES)}")
    paths = [settings.resolved_config_dir / CREATIVE_FILE]
    if language != "de":
        paths.append(settings.resolved_config_dir / f"creative.{language}.yaml")
    try:
        modified = tuple(path.stat().st_mtime for path in paths)
    except OSError as exc:
        raise ConfigurationError(f"Configuration file not found: {exc.filename}") from exc
    return with_offer(_load_cached(tuple(map(str, paths)), modified), config_for_settings(settings).offer)
