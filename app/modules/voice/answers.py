"""Asks the local model about words that no rule explains. It may only name one label from a fixed list, and, for a question,
write an answer that is used if every word of it is covered by the facts."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.ai.base import AIProvider, StructuredRequest
from app.ai.errors import AIError
from app.modules.voice.config import OBJECTIONS, VoiceConfig
from app.modules.voice.dialogue import Reading

log = logging.getLogger(__name__)
_WORD = re.compile(r"[^\W\d_]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_NOT = re.compile(r"\b(?:nicht|kein\w*|nie\w*|ohne|nur|immer|jederzeit|alle\w*|not|no|none|never|without|only|always|anytime|all|any)\b|n't\b", re.I)


class Understood(BaseModel):
    model_config = ConfigDict(extra="ignore")
    # No yes, no or callback: the model never gives consent, books, or ends a call.
    meaning: Literal[(*OBJECTIONS, "question", "other")] = Field(
        description="question: fragt etwas; ein Einwand: " + ", ".join(OBJECTIONS) + "; other: nichts davon")
    topic: str = Field(max_length=40, description="Name des Fakts, der die Frage beantwortet, zum Beispiel menu. Leer, wenn keiner sie beantwortet")
    known: bool = Field(description="true nur, wenn die Fakten die Frage beantworten")
    answer: str = Field(max_length=600)


class Label(BaseModel):
    """The whole answer about a sentence that is no question: one word, so that it arrives in time."""

    model_config = ConfigDict(extra="ignore")
    meaning: Literal[(*OBJECTIONS, "other")]


def label_request(heard: str, config: VoiceConfig, task: str = "voice") -> StructuredRequest[Label]:
    return StructuredRequest(prompt='"' + heard.replace('"', "'")[:500] + '"', output_model=Label, system=config.ai.label_system, task=task, max_output_tokens=40)


def ask_label(heard: str, provider: AIProvider, config: VoiceConfig) -> Reading:
    """Which objection a sentence names that no rule explains. Anything else stays unclear."""
    try:
        meaning = provider.generate(label_request(heard, config)).value.meaning
    except AIError as exc:
        log.warning("The local model did not help in the call: %s", exc.code)
        return Reading(by="fallback")
    return Reading(meaning, by="ai") if meaning in OBJECTIONS else Reading(by="ai")


def _stem(word: str) -> str:
    low = word.lower()
    return re.sub(r"(?:en|er|es|em|e|n|s|t)$", "", low) if len(low) > 4 else low


def holds(answer: str, facts: Sequence[str], config: VoiceConfig) -> bool:
    """Every longer word and every number has to come from the facts. "Glutenfrei" does not, so it can never be promised."""
    if not 15 <= len(answer) <= config.ai.max_answer_chars or answer.count("?") or _NOT.search(answer):
        return False
    source = " ".join(facts)
    known = {_stem(w) for w in (*_WORD.findall(source), *config.ai.allowed_words)}
    return all(_stem(w) in known for w in _WORD.findall(answer) if len(w) > 3) and set(_NUMBER.findall(answer)) <= set(_NUMBER.findall(source))


def ask_model(heard: str, question: str, facts: Sequence[str], provider: AIProvider, config: VoiceConfig, *, allowed: Sequence[str] | None = None) -> Reading:
    """A question the model cannot answer from the facts stays a question, and the agent passes it on to a colleague.
    `allowed` are the facts an answer may state, if not all of them."""
    ai = config.ai
    prompt = ai.prompt.format(facts="\n".join(f"- {f}" for f in facts), question=question, heard=heard.replace('"', "'")[:500])
    try:
        got = provider.generate(StructuredRequest(prompt=prompt, output_model=Understood, system=ai.system, task="voice", max_output_tokens=ai.max_output_tokens)).value
    except AIError as exc:
        log.warning("The local model did not help in the call: %s", exc.code)
        return Reading("unclear", by="fallback")
    if got.meaning == "question":
        answer = " ".join(got.answer.split())
        if not got.known:
            return Reading("question", by="ai")
        if holds(answer, facts if allowed is None else allowed, config):
            return Reading("question", answer=answer, by="ai")
        # Its own words are not covered by the facts, but it may still have found the right prepared answer.
        return Reading("question", topic=got.topic if got.topic in config.answers else None, by="ai")
    return Reading("unclear" if got.meaning == "other" else got.meaning, by="ai")
