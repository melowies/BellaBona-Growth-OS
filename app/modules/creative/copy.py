"""Headline and text for one brief: written by the local model, or taken from the angle library.

The model words the headline, the line below it and the text of the advert, and picks which facts appear. The facts
themselves are always printed as they stand in creative.yaml, so it cannot reword them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass

from pydantic import BaseModel, Field

from app.ai.base import AIProvider, StructuredRequest
from app.ai.errors import AIError
from app.core.config_loader import PersonaConfig
from app.modules.creative.claims import claim_problems
from app.modules.creative.config import FACTS_PER_CREATIVE, Angle, CreativeConfig, Fact, Hook

MODEL, PREPARED = "model", "prepared"


@dataclass(frozen=True)
class Copy:
    headline: str
    subline: str
    facts: list[Fact]
    primary_text: str
    ad_headline: str
    source: str
    note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {**asdict(self), "facts": [{"key": f.key, "title": f.title, "text": f.text} for f in self.facts]}


class CopyAnswer(BaseModel):
    headline: str = Field(description="Überschrift der Anzeige")
    subline: str = Field(description="Ein Satz unter der Überschrift, der den Nutzen für die Zielgruppe nennt")
    primary_text: str = Field(description="Begleittext der Anzeige, ein kurzer Satz")
    fact_keys: list[str] = Field(min_length=FACTS_PER_CREATIVE, max_length=FACTS_PER_CREATIVE,
                                 description="Drei verschiedene Schlüssel aus der Liste der Fakten")


class EnglishCopyAnswer(CopyAnswer):
    headline: str = Field(description="Headline of the advert")
    subline: str = Field(description="One sentence below the headline that names the benefit for the audience")
    primary_text: str = Field(description="Text that accompanies the advert, one short sentence")
    fact_keys: list[str] = Field(min_length=FACTS_PER_CREATIVE, max_length=FACTS_PER_CREATIVE,
                                 description="Three different keys from the list of facts")


@dataclass(frozen=True)
class _Words:
    """The instructions in the language of the advert: a small model stays in the language it is asked in."""

    answer: type[CopyAnswer]
    system: str
    prompt: str
    again: str
    none: str
    letters: int  # per word, with room for a long one


_WORDS = {
    "de": _Words(CopyAnswer, """"Du schreibst deutsche Anzeigentexte für Bella&Bona, einen Lieferdienst für Mittagessen im Büro.
Die Anzeige richtet sich an Unternehmen, nicht an Endkunden. Sprich die Zielgruppe mit Sie an oder schreibe ohne Anrede.
Regeln:
- Nenne nur Eigenschaften des Angebots, die in den Fakten stehen. Erfinde nichts dazu.
- Keine Zahlen außer denen in den Fakten. Uhrzeiten sind in einer Szene erlaubt.
- Keine Kundenstimmen, Zitate, Bewertungen, Statistiken, Auszeichnungen oder Firmennamen.
- Kein Wort zu Ersparnis, Rabatt, Steuern, Gesundheit, Bio, Nachhaltigkeit, Pünktlichkeit oder Garantien.
- Keine Anführungszeichen, keine Emojis, keine Hashtags. Kurze, natürliche Sätze in korrektem Deutsch.""", """Zielgruppe: {persona}
Probleme der Zielgruppe: {pains}
Ziele der Zielgruppe: {goals}

Idee der Anzeige: {scenario}
Figur: {character}
Art der Überschrift: {hook}
Beispiel für eine Überschrift dieser Art (nicht abschreiben): {example}

Probleme und Ziele helfen dir nur, den Ton zu treffen. Behaupte nicht, dass das Angebot sie löst.

Fakten zum Angebot, alles andere ist verboten:
{facts}

Länge, streng einhalten:
- headline: höchstens {headline} Wörter
- subline: ein Satz, höchstens {subline} Wörter
- primary_text: ein kurzer Satz, höchstens {primary_text} Wörter""",
                 "Dein letzter Vorschlag wurde abgelehnt: {note}. Schreibe einen neuen.", "keine Angabe", 9),
    "en": _Words(EnglishCopyAnswer, """You write English adverts for Bella&Bona, a service that delivers lunch to offices.
The advert speaks to companies, not to consumers. Address the audience as you, or write without addressing anyone.
Rules:
- Only name features of the offer that are in the facts. Do not add anything.
- No numbers except those in the facts. Times of day are allowed in a scene.
- No customer voices, quotations, reviews, statistics, awards or company names.
- Not a word about savings, discounts, taxes, health, organic food, sustainability, punctuality or guarantees.
- No quotation marks, no emojis, no hashtags. Short, natural sentences in correct British English.""", """Audience: {persona}
Problems of the audience: {pains}
Goals of the audience: {goals}

Idea of the advert: {scenario}
Character: {character}
Kind of headline: {hook}
Example of a headline of this kind (do not copy it): {example}

Problems and goals only help you to find the right tone. Do not claim that the offer solves them.

Facts about the offer, everything else is forbidden:
{facts}

Length, strictly:
- headline: at most {headline} words
- subline: one sentence, at most {subline} words
- primary_text: one short sentence, at most {primary_text} words""",
                 "Your last suggestion was rejected: {note}. Write a new one.", "not given", 7),
}


def prepared_copy(angle: Angle, hook: Hook, persona_key: str, config: CreativeConfig, note: str = "") -> Copy:
    return Copy(
        headline=angle.headlines[hook.key], subline=config.persona_line(persona_key),
        facts=[config.fact(key) for key in angle.facts], primary_text=angle.primary_text,
        ad_headline=config.ad_headline, source=PREPARED, note=note,
    )


def _prompt(angle: Angle, hook: Hook, persona: PersonaConfig, config: CreativeConfig) -> str:
    words, limits = _WORDS[config.language], config.limits
    return words.prompt.format(
        persona=getattr(persona, f"title_{config.language}"), pains=", ".join(persona.pains) or words.none,
        goals=", ".join(persona.goals) or words.none, scenario=angle.scenario, character=angle.character,
        hook=hook.instruction, example=angle.headlines[hook.key],
        facts="\n".join(f"- {fact.key}: {fact.title}. {fact.text}" for fact in config.facts),
        # A model counts words better than characters.
        **{name: getattr(limits, name) // words.letters for name in ("headline", "subline", "primary_text")},
    )


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _problems(answer: CopyAnswer, example: str, config: CreativeConfig, taken: Collection[str]) -> list[str]:
    limits, known = config.limits, {fact.key for fact in config.facts}
    problems: list[str] = []
    for name, limit in (("headline", limits.headline), ("subline", limits.subline), ("primary_text", limits.primary_text)):
        text = _clean(getattr(answer, name))
        if not text:
            problems.append(f"{name} is empty")
        elif len(text) > limit:
            problems.append(f"{name} has {len(text)} characters, at most {limit} are allowed")
        problems += [f"{name} {problem}" for problem in claim_problems(text, config)]
    if _clean(answer.headline).casefold() == example.casefold():
        problems.append("headline is a copy of the example")
    if _clean(answer.headline).casefold() in taken:
        problems.append("headline is already used by another creative")
    if len(set(answer.fact_keys)) != FACTS_PER_CREATIVE or not set(answer.fact_keys) <= known:
        problems.append("fact_keys are not three different known facts")
    return problems


def write_copy(
    angle: Angle, hook: Hook, persona: PersonaConfig, config: CreativeConfig, provider: Callable[[], AIProvider],
    taken: Collection[str] = (),
) -> Copy:
    """Never fails: without a usable answer the prepared text is returned, with the reason.

    `taken`: headlines other creatives already use, in lower case."""
    note, words = "", _WORDS[config.language]
    try:
        ai = provider()
    except AIError as exc:
        return prepared_copy(angle, hook, persona.key, config, f"The local model was not used: {exc.message}")
    try:
        prompt = _prompt(angle, hook, persona, config)
        for attempt in range(config.model_retries + 1):
            extra = f"\n\n{words.again.format(note=note)}" if note else ""
            answer = ai.generate(StructuredRequest(
                prompt=prompt + extra, output_model=words.answer, system=words.system, task="creative_copy",
                max_output_tokens=400, temperature=0.7, seed=7 + attempt,
            )).value
            problems = _problems(answer, angle.headlines[hook.key], config, taken)
            if not problems:
                return Copy(
                    headline=_clean(answer.headline), subline=_clean(answer.subline),
                    facts=[config.fact(key) for key in answer.fact_keys], primary_text=_clean(answer.primary_text),
                    ad_headline=config.ad_headline, source=MODEL,
                )
            note = "; ".join(problems)
        return prepared_copy(angle, hook, persona.key, config, f"The text of the model was rejected: {note}"[:500])
    except AIError as exc:
        return prepared_copy(angle, hook, persona.key, config, f"The local model gave no answer: {exc.message}"[:500])
    finally:
        ai.close()
