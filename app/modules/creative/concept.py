"""Validated AI concepts for the public Creative Studio."""

from __future__ import annotations

import random
import re
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app import i18n
from app.core.config_loader import AppConfig, CityConfig, PersonaConfig
from app.modules.creative.claims import claim_problems
from app.modules.creative.config import Angle, CreativeConfig


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    angle_title: str = Field(min_length=1, max_length=60)
    insight: str = Field(min_length=1, max_length=160)
    scenario: str = Field(min_length=1, max_length=240)
    hook: str = Field(min_length=1, max_length=90)
    headline: str = Field(min_length=1, max_length=60)
    supporting_copy: str = Field(min_length=1, max_length=160)
    cta: str = Field(min_length=1, max_length=28)
    visual_direction: str = Field(min_length=1, max_length=240)
    image_prompt: str = Field(min_length=1, max_length=400)
    people: Literal["none", "illustrative"] = "none"


# Things that carry writing. FLUX paints invented letters on them, whatever the "no text" frame says. The model writes
# image prompts in English also for German briefs, so both languages are always checked.
_WRITING = re.compile(
    r"\b(?:(?:touch)?screens?|tablets?|laptops?|(?:smart)?phones?|monitors?|computers?|digital (?:displays?|interfaces?)|documents?|paperwork|papers"
    r"|spreadsheets?|(?:bar |pie )?charts?|graphs?|diagrams?|dashboards?|invoices?|receipts?|(?:sticky |post-it )?notes|note(?:books?|pads?)"
    r"|whiteboards?|calendars?|clocks?|signs?|signage|labels?|posters?|menu cards?|books?|newspapers?|badges?|numbers?|figures|letters"
    r"|\w*bildschirm\w*|handys?|telefon\w*|\w*dokument\w*|unterlagen|\w*tabellen?|\w*diagramm\w*|grafik(?:en)?|\w*rechnung(?:en)?"
    r"|quittung(?:en)?|belege?|\w*zetteln?|notiz\w*|kalender\w*|wanduhr\w*|schild(?:er|ern)?|etikett\w*|speisekarten?|\w*plakat\w*"
    r"|zahlen|ziffern|\w*listen?)\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:no|without|ohne|keine?[nr]?)\s+(?:visible |legible |lesbare )?\w+(?:,?\s+(?:or|and|oder|und)\s+(?:no |keine )?\w+)*", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
SAFE_SCENE = "Fresh, varied lunch dishes in reusable bowls on a bright wooden office table."


def painted_writing(prompt: str) -> str | None:
    """The first thing in an image prompt that would be painted with writing on it."""
    found = _WRITING.search(_NEGATED.sub("", prompt))
    return found.group(0) if found else None


def safe_image_prompt(prompt: str) -> str:
    """The prompt without the sentences that ask for such a thing. What they showed is replaced by the food."""
    if not painted_writing(prompt):
        return prompt
    kept = " ".join(part for part in _SENTENCE.split(prompt) if not painted_writing(part))
    return f"{SAFE_SCENE} {kept}".strip()[:400]


_WORD = re.compile(r"\w{4,}")


def repeated_fields(brief: Brief, avoid: list[str]) -> dict[str, list[str]]:
    """Title, hook and headline that say again what an earlier brief said."""
    earlier = [set(_WORD.findall(text.casefold())) for text in avoid]
    problems = {}
    for field in ("angle_title", "hook", "headline"):
        text = getattr(brief, field)
        words = set(_WORD.findall(text.casefold()))
        if any(text.casefold() == used.casefold() for used in avoid) or any(
            len(words & used) >= 2 and len(words & used) >= 0.75 * min(len(words), len(used)) for used in earlier
        ):
            problems[field] = ["repeats an earlier advert"]
    return problems


_IDENTITY = {
    "de": re.compile(
        r"\b(?:Herr|Frau|Dr\.?|Prof\.?)\s+[A-ZÄÖÜ][\wÄÖÜäöüß'-]+"
        r"(?:\s+[A-ZÄÖÜ][\wÄÖÜäöüß'-]+)?\b"
        r"|\b[A-ZÄÖÜ][a-zäöüß'-]+\s+(?:sagt|sagte|meint|berichtet|empfiehlt)\b"
        r"|\b(?:CEO|CFO|Geschäftsführer(?:in)?|Personalleiter(?:in)?)\s+(?:bei|von)\s+"
        r"[A-ZÄÖÜ][\wÄÖÜäöüß&.-]+(?:\s+[A-ZÄÖÜ][\wÄÖÜäöüß&.-]+)?",
    ),
    "en": re.compile(
        r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?\s+[A-Z][A-Za-z'-]+"
        r"(?:\s+[A-Z][A-Za-z'-]+)?\b"
        r"|\b[A-Z][a-z'-]+\s+(?:says|said|reports|recommends)\b"
        r"|\b(?:CEO|CFO|director|manager|HR lead|team lead)\s+(?:at|of|for)\s+"
        r"[A-Z][A-Za-z&.-]+(?:\s+[A-Z][A-Za-z&.-]+)?",
    ),
}
def _has_identity(text: str, language: str) -> bool:
    return bool(_IDENTITY[language].search(text))


def brief_problems(brief: Brief, creative: CreativeConfig) -> dict[str, list[str]]:
    """Return claim and identity problems keyed by the field that must be repaired."""
    problems: dict[str, list[str]] = {}
    for field in (
        "angle_title", "insight", "scenario", "hook", "headline", "supporting_copy",
        "cta", "visual_direction", "image_prompt",
    ):
        text = getattr(brief, field)
        field_problems = claim_problems(text, creative)
        if _has_identity(text, creative.language):
            field_problems.append("names a person or company")
        if field_problems:
            problems[field] = field_problems
    return problems


def text_problems(text: str, creative: CreativeConfig) -> list[str]:
    problems = claim_problems(text, creative)
    if _has_identity(text, creative.language):
        problems.append("names a person or company")
    return problems


_SYSTEM = {
    "de": """Du entwickelst deutsche Werbeideen für Bella&Bona, einen Mittagessens-Lieferdienst für Büros.
Schreibe kurze, natürliche Texte. Sprich Unternehmen an.
Verwende ausschließlich Angebotsfakten aus dem Prompt. Erfinde keine Namen, Kunden, Zitate, Preise, Zahlen,
Unternehmen, Eigenschaften, Wirkungen, Gesundheitsversprechen, Bewertungen oder Serviceversprechen.
Keine Anführungszeichen. Nenne keine echten oder erfundenen Personen. Bildideen ohne Schrift, Logos oder Markennamen.
Schreibe nichts über Ersparnis, Steuern, Gesundheit, Nachhaltigkeit, Zuverlässigkeit, Kostenkontrolle, weniger Aufwand
oder besseren Zusammenhalt. Alle Felder auf Deutsch, nur image_prompt auf Englisch.
Gestaltung: Die Überschrift hat drei bis acht Wörter, ist prägnant und in der Vorschau sofort lesbar.
Der Begleittext ist ein einziger kurzer Satz. Variiere die Ideenart von Anfrage zu Anfrage: trockener Humor,
eine typische Bürosituation, ein emotionaler Mittagessen-Moment, ein fairer Kostenvergleich nur mit den bestätigten
Preisfakten oder eine klare visuelle Metapher.""",
    "en": """You create English advertising concepts for Bella&Bona, a lunch delivery service for offices.
Write short, natural copy for businesses.
Use only offer facts provided in the prompt. Invent no names, customers, quotations, prices, numbers, companies,
features, effects, health claims, testimonials or service promises.
No quotation marks. Name no real or fictional people. Visual ideas contain no text, logos or brand names.
Write nothing about savings, tax, health, sustainability, reliability, cost control, less effort or better team spirit.
Art direction: the headline is three to eight words, punchy and instantly readable in a mobile feed.
The supporting copy is one short sentence. Vary the concept type from request to request: dry humour,
an everyday office situation, an emotional lunch moment, a fair cost comparison using only the confirmed
price facts, or a clear visual metaphor.""",
}

_PROMPT = {
    "de": """Zielgruppe: {persona}
Stadt: {city}
Kampagnenziel: {objective}
Format: {format}
Schmerzpunkte der Zielgruppe: {pains}
Ziele der Zielgruppe: {goals}
Schmerzpunkte und Ziele bestimmen nur den Ton. Behaupte nicht, dass das Angebot sie erfüllt.

Bestätigte Angebotsfakten (alle anderen Angebotsaussagen sind verboten):
{facts}

{angle_context}
Bereits verwendete Titel und Aufhänger. Wähle eine andere Idee und andere Worte: {avoid}
{custom_context}

Erstelle einen originellen Blickwinkel mit Insight, konkreter Szene, Aufhänger, Überschrift, Begleittext,
Call-to-Action, visueller Richtung und einem Bildprompt. Behaupte nicht, dass das Angebot ein Problem löst.
Überschrift: drei bis acht Wörter, groß und sofort lesbar. Begleittext: ein kurzer Satz. Prüfe jeden Satz gegen die
bestätigten Angebotsfakten.
Der Bildprompt beschreibt eine appetitliche Szene mit Essen im Büro: natürliches Tageslicht, kräftige frische Farben,
professionelle Commercial-Food-Fotografie, realistische Texturen, saisonale Zutaten, bewusster Bildaufbau mit ruhiger
Fläche für Text. Keine Schrift, Logos oder Marken, keine Bildschirme, Tablets, Telefone, Dokumente, Diagramme, Zahlen
oder Schilder und keine generische Stockfoto-Anmutung.
Setze people auf illustrative nur für eine klar stilisierte, fiktive Person, sonst auf none.""",
    "en": """Audience: {persona}
City: {city}
Campaign objective: {objective}
Format: {format}
Audience pain points: {pains}
Audience goals: {goals}
Pain points and goals only set the tone. Do not claim that the offer meets them.

Confirmed offer facts (all other offer claims are forbidden):
{facts}

{angle_context}
Titles and hooks already used. Choose a different idea and different words: {avoid}
{custom_context}

Create an original angle with an insight, concrete scene, hook, headline, supporting copy,
call to action, visual direction and image prompt. Do not claim the offer solves a problem.
Headline: three to eight words, large and instantly readable. Supporting copy: one short sentence. Check every
sentence against the confirmed offer facts.
The image prompt describes an appetising scene with food in an office: natural daylight, vibrant fresh colours,
professional commercial food photography, realistic textures, appetising ingredients, an intentional composition
with calm negative space for text. No text, logos or brand names, and no screens, tablets, phones, documents,
charts, numbers or signs, and nothing that looks like a generic stock photo.
Set people to illustrative only for a clearly stylised fictional person; otherwise set it to none.""",
}


def pick_surprise_inputs(
    app_config: AppConfig, creative: CreativeConfig
) -> tuple[PersonaConfig, CityConfig, Angle]:
    """Choose a random persona, supported city and angle suited to that persona."""
    persona = random.choice(app_config.personas.personas)
    city = random.choice(app_config.cities.cities)
    angles = [angle for angle in creative.angles if not angle.personas or persona.key in angle.personas]
    return persona, city, random.choice(angles or creative.angles)


def build_prompt(
    persona: PersonaConfig,
    *,
    city: str,
    objective: str,
    format: str,
    creative: CreativeConfig,
    avoid: list[str],
    angle: Angle | None = None,
    custom_angle: str = "",
) -> str:
    """Build a grounded prompt from configured audience and offer facts."""
    language = creative.language
    title = persona.title_de if language == "de" else persona.title_en
    facts = "\n".join(f"- {fact.title}: {fact.text}" for fact in creative.facts)
    angle_context = ""
    if angle:
        angle_context = f"Ausgangsidee: {angle.scenario}" if language == "de" else f"Starting idea: {angle.scenario}"
    custom_context = ""
    if custom_angle:
        custom_context = f"Eigener Blickwinkel: {custom_angle}" if language == "de" else f"Custom angle: {custom_angle}"
    prompt = _PROMPT[language].format(
        persona=title,
        city=city,
        objective=objective,
        format=format,
        pains=", ".join(persona.pains) or ("keine angegeben" if language == "de" else "none given"),
        goals=", ".join(persona.goals) or ("keine angegeben" if language == "de" else "none given"),
        facts=facts,
        angle_context=angle_context,
        avoid="; ".join(avoid) or ("keine" if language == "de" else "none"),
        custom_context=custom_context,
    )
    return prompt


def angle_title(creative: CreativeConfig, angle: Angle) -> str:
    """The configured label is English in every language, because it is a label of the interface."""
    if creative.language == i18n.DEFAULT:
        return angle.label
    return _labels(creative.language).get(angle.label, angle.label)


@lru_cache(maxsize=4)
def _labels(language: str) -> dict[str, str]:
    return i18n.read_dictionary(language)["creative"]


def template_angle(creative: CreativeConfig, persona_key: str, avoid: list[str] | None = None) -> Angle:
    """The first configured angle that fits the persona and was not shown yet."""
    candidates = [
        angle for angle in creative.angles
        if not angle.personas or persona_key in angle.personas
    ] or creative.angles
    avoided = {title.casefold() for title in (avoid or [])}
    return next((item for item in candidates if not {item.label.casefold(), angle_title(creative, item).casefold()} & avoided), candidates[0])


def brief_basis(creative: CreativeConfig, angle: Angle, persona_key: str, city: str = "") -> dict[str, Any]:
    """What a brief was made from. The studio draws from this, never from its current controls."""
    fact = creative.fact(angle.facts[0])
    return {
        "angle": angle.key,
        "persona": persona_key,
        "city": city,
        "language": creative.language,
        "fact": {"key": fact.key, "title": fact.title, "text": fact.text},
    }


def with_field(brief: Brief, field: str, source: Brief) -> Brief:
    """`brief` with one field of `source`. Whether people are shown belongs to the image prompt."""
    update = {field: getattr(source, field)}
    if field == "image_prompt":
        update["people"] = source.people
    return brief.model_copy(update=update)


def template_brief(
    creative: CreativeConfig, persona_key: str, *, angle: Angle | None = None, avoid: list[str] | None = None
) -> Brief:
    """Return the closest configured angle when AI is unavailable or its copy is rejected."""
    angle = angle or template_angle(creative, persona_key, avoid)
    hook_key = next(iter(angle.headlines))
    title = angle_title(creative, angle)
    insight = angle.character or angle.scenario
    # A scene may name an invoice, which the claim rules refuse; the brief could then not be edited field by field.
    scenario = angle.primary_text if text_problems(angle.scenario, creative) else angle.scenario
    return Brief(
        angle_title=title[:60],
        insight=insight[:160],
        scenario=scenario[:240],
        hook=angle.headlines[hook_key][:90],
        headline=angle.headlines[hook_key][:60],
        supporting_copy=angle.primary_text[:160],
        cta=creative.cta[:28],
        visual_direction=(angle.character or angle.scenario)[:240],
        image_prompt=safe_image_prompt(f"{angle.scenario} {angle.character}".strip()[:400]),
        people="illustrative" if angle.fictional else "none",
    )
