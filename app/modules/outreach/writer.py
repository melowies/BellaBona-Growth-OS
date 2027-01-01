"""Writes the drafts of one company. The frame and everything about Bella&Bona come from config/outreach.yaml or its translation. Only the sentence
about the company may come from the local model, and only if every word of it holds against the accepted facts."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from app.ai.base import AIProvider, StructuredRequest
from app.ai.errors import AIError
from app.modules.outreach.config import OutreachConfig, Persona, Step, Words
from app.modules.outreach.facts import CONTACT, CompanyFact, contact_for

_WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_TASK = re.compile(r"(?:email|linkedin)-\d+")
_FACT = re.compile(r"\bF\d+\b")
_TEMPLATE_ONLY = ("location", "work_type", "meals")
_OFFICE_ROLE = re.compile(r"(?i)engineer|entwickl|developer|ingenieur|manager|consultant|berater|sales|vertrieb|marketing|controll|projekt|informatik|sachbearbeit|kauf(?:mann|frau|leute)")


@dataclass(frozen=True)
class Slot:
    """The sentence about the company in one step, and the facts it may use."""

    channel: str
    number: int
    purpose: str
    facts: tuple[CompanyFact, ...]

    @property
    def key(self) -> str:
        return f"{self.channel}-{self.number}"


@dataclass
class Draft:
    channel: str
    number: int
    step: Step
    subject: str | None
    paragraphs: list[list[dict[str, object]]]
    problems: list[str] = field(default_factory=list)

    @property
    def body(self) -> str:
        return "\n\n".join(" ".join(str(s["text"]) for s in p) for p in self.paragraphs)

    @property
    def sentences(self) -> list[dict[str, object]]:
        return [s for p in self.paragraphs for s in p]

    @property
    def by_ai(self) -> bool:
        return any(s["by"] == "ai" for s in self.sentences)


class _Sentence(BaseModel):
    model_config = ConfigDict(extra="ignore")
    task: str = Field(max_length=60, description="Name der Aufgabe, zum Beispiel email-1")
    sentence: str = Field(max_length=600)
    facts: list[str] = Field(max_length=6, description="Nur die Nummern der verwendeten Fakten, zum Beispiel F1")


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sentences: list[_Sentence] = Field(max_length=16)


# ------------------------------------------------------------------ choosing facts
def plan_slots(facts: Sequence[CompanyFact], persona: Persona, config: OutreachConfig, variant: int = 0) -> list[Slot]:
    """Which fact is used in which step: what matters to the persona first, and no fact twice in one channel."""
    def text(f: CompanyFact) -> bool:
        return f.kind in config.fact_texts or f.kind.split(":")[0] in config.fact_texts

    usable = [f for f in facts if f.kind != CONTACT and text(f)]
    # Several open positions are one thing to say: the most telling title, and never a second sentence about hiring.
    roles = [f for f in usable if f.is_a(["hiring", "buying_signal:relevant_vacancy"])]
    if roles:
        best = min(roles, key=lambda f: (f.kind != "hiring:role", not _OFFICE_ROLE.search(f.words), len(f.words)))
        usable = [f for f in usable if f not in roles or f is best]
    benefits = sorted((f for f in usable if f.is_a(["benefit"])), key=lambda f: list(config.benefit_words.values()).index(f.words))
    slots = []
    for channel, settings in config.channels.items():
        size = config.max_benefits[channel]
        groups = [tuple(benefits[i:i + size]) for i in range(0, len(benefits), size)] + [(f,) for f in usable if not f.is_a(["benefit"])]

        def order(group: tuple[CompanyFact, ...]) -> tuple[int, int]:
            wanted = next((n for n, k in enumerate(persona.prefers) if group[0].is_a([k])), len(persona.prefers))
            return (group[0].kind == "location", wanted)  # the town alone says least

        groups.sort(key=order)
        strong = [g for g in groups if g[0].kind != "location"]
        if strong and variant:
            turn = variant % len(strong)
            groups = strong[turn:] + strong[:turn] + [g for g in groups if g[0].kind == "location"]
        slots += [Slot(channel, n, s.purpose, g) for n, (s, g) in enumerate(zip(settings.steps, _spread(groups)), start=1)]
    return slots


def _spread(groups: list[tuple[CompanyFact, ...]]) -> list[tuple[CompanyFact, ...]]:
    """Two sorts of facts in a row read better than two lists of benefits."""
    out: list[tuple[CompanyFact, ...]] = []
    rest = list(groups)
    while rest:
        last = out[-1][0].kind.split(":")[0] if out else None
        pick = next((g for g in rest if g[0].kind.split(":")[0] != last), rest[0])
        rest.remove(pick)
        out.append(pick)
    return out


# ------------------------------------------------------------------ texts from the configuration
def _joined(items: Sequence[str], words: Words) -> str:
    last = words.and_long if any(f" {words.and_} " in i for i in items) else words.and_
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}"


def _values(facts: Sequence[CompanyFact], words: Words) -> dict[str, str]:
    first = facts[0]
    site = "own" if first.own_site else "other"
    return {"value": _joined([f.words for f in facts], words), "town": first.town, "source": getattr(words.source, site), "according": getattr(words.according, site)}


def template_sentence(slot: Slot, config: OutreachConfig) -> str:
    kind = slot.facts[0].kind
    text = config.fact_texts.get(kind) or config.fact_texts[kind.split(":")[0]]
    return text.of(slot.channel, slot.purpose).format(**_values(slot.facts, config.words))


def _cased(text: str, words: Words, *, small: bool) -> str:
    if small and words.small_start:
        first = re.match(r"\w+", text)
        return text[0].lower() + text[1:] if first and first.group().lower() in words.small_start else text
    return text[0].upper() + text[1:]


# ------------------------------------------------------------------ the local model
def _stem(word: str, words: Words) -> str:
    """"Angeboten" and "Angebote" are the same word, and so are "company" and "companies"."""
    low = word.lower()
    return re.sub(rf"(?:{words.endings.pattern})$", "", low) if len(low) > 4 else low


def check_sentence(text: str, cited: Sequence[str], slot: Slot, config: OutreachConfig) -> str | None:
    """Why a sentence of the model must not be used, in words for the page. None if it holds."""
    ai, words, facts = config.ai, config.words, [f for f in slot.facts if f.id in cited]
    low, template = text.lower(), template_sentence(slot, config)
    if not cited or len(facts) != len(set(cited)):
        return "it names no accepted fact, or one that was not offered"
    if len(text) > ai.max_sentence_chars[slot.channel]:
        return "it is too long"
    if len(text) < 25 or not re.search(r"[.?]$", text) or len(re.findall(r"[.?!:;](?:\s|$)", text)) > 2 or "\n" in text:
        return "it is not one complete sentence"
    if words.informal.search(text):
        return "it does not address the company formally"
    if bad := next((w for w in ai.forbidden if w in low), None):
        return f"it uses \"{bad}\", which no fact can support"
    if "website" in low and not all(f.own_site for f in facts):
        return "it names the company's website, but a cited fact comes from another source"
    if words.our_side.search(words.we_read.sub("", text)):
        return "it speaks about us instead of the company"
    if " ".join(text.lower().split()) == " ".join(template.lower().split()):
        return "it only repeats the template"
    for word, kinds in ai.claims.items():
        if re.search(rf"\b{word}", low) and not any(f.is_a(kinds) for f in facts):
            claim = re.sub(r"\(.*?\)\??|\\b", "", word)
            return f"it claims \"{claim}\", which no cited fact says"
    strict = words.check == "all"
    known = " ".join((template, *(f"{f.words} {f.town} {'' if strict else f.quotation}" for f in facts)))
    if number := next((n for n in _NUMBER.findall(text) if n not in _NUMBER.findall(" ".join(f.words for f in facts))), None):
        return f"the number {number} is in no cited fact"
    names = {_stem(w, words) for w in (*_WORD.findall(known), *ai.allowed_nouns, *words.polite)}
    for n, match in enumerate(_WORD.finditer(text)):
        word = match.group()
        if n == 0 and word.lower() in words.small_start:
            continue
        if (word[0].isupper() or strict and len(word) >= 3) and _stem(word, words) not in names:
            return f"\"{word}\" is in no cited fact"
    for f in facts:
        if f.kind in ("site_headcount", "employee_count") and f.words.lower() not in low:
            return "it does not repeat the number as the source states it"
        telling = [w for w in _WORD.findall(f.words) if len(w) >= (5 if strict or w[0].isupper() else 9)]
        if f.is_a(["benefit", "location"]) and not any(w.lower()[:6] in low for w in telling):
            return "it does not mention a fact that it cites"
    return None


def ask_model(slots: Sequence[Slot], persona_words: str, cares_about: str, provider: AIProvider, config: OutreachConfig, *, seed: int = 7) -> tuple[dict[str, tuple[str, list[str]]], dict[str, str]]:
    """(sentences that hold, by slot; the reason for each one that does not). Raises AIError if the model does not answer."""
    numbers = {f.id: f"F{n}" for n, f in enumerate(dict.fromkeys(f for s in slots for f in s.facts), start=1)}
    ids = {v: k for k, v in numbers.items()}
    def stated(f: CompanyFact) -> str:
        """A quotation stays German, so another language gets the English words of the page."""
        return f.words or (f.shown if config.words.check == "all" else f.quotation)

    tasks = "\n\n".join(config.ai.task.format(
        key=s.key, purpose=config.words.purposes[s.purpose], limit=config.ai.max_sentence_chars[s.channel] - 40,
        facts=", ".join(f"{numbers[f.id]} = {stated(f)}" for f in s.facts), template=_cased(template_sentence(s, config), config.words, small=False)) for s in slots)
    prompt = config.ai.prompt.format(reader=persona_words, cares_about=cares_about, tasks=tasks)
    answer = provider.generate(StructuredRequest(
        prompt=prompt, output_model=_Answer, system=config.ai.system, task="outreach", max_output_tokens=config.ai.max_output_tokens, temperature=config.ai.temperature, seed=seed)).value
    good: dict[str, tuple[str, list[str]]] = {}
    refused: dict[str, str] = {}
    by_key = {s.key: s for s in slots}
    for item in answer.sentences:
        name = _TASK.search(item.task)
        slot = by_key.get(name.group() if name else "")
        if slot is None or slot.key in good:
            continue
        text, cited = " ".join(item.sentence.split()), list(dict.fromkeys(ids.get(n, "?") for f in item.facts for n in _FACT.findall(f)))
        if reason := check_sentence(text, cited, slot, config):
            refused[slot.key] = f"Sentence of the model not used, because {reason}: \"{text[:300]}\""
        else:
            good[slot.key] = (text, cited)
            refused.pop(slot.key, None)
    for slot in slots:
        if slot.key not in good:
            refused.setdefault(slot.key, "The model gave no sentence for this step.")
    return good, refused


# ------------------------------------------------------------------ the finished drafts
def compose(
    facts: Sequence[CompanyFact], *, company: str, city: str, persona_key: str, config: OutreachConfig, offer: Mapping[str, str], slots: Sequence[Slot],
    sentences: Mapping[str, tuple[str, list[str]]], only: tuple[str, int] | None = None,
) -> list[Draft]:
    persona, contact = config.personas[persona_key], contact_for(facts, persona_key)
    common = {**offer, "company": company, "sender": config.sender, "contact": contact.words if contact else ""}
    launch = city.casefold() in {c.casefold() for c in config.launch_cities}
    by_key = {s.key: s for s in slots}

    def plain(text: str, kind: str, cites: Sequence[str] = ()) -> dict[str, object]:
        return {"text": text.format(**common), "kind": kind, "facts": list(cites), "by": "template"}

    def part(name: str, slot: Slot | None) -> dict[str, object] | None:
        kind, _, key = name.partition(":")
        if name == "greeting":
            return plain(config.texts["greeting_named" if contact else "greeting"], "greeting", [contact.id] if contact else ())
        if name == "personal":
            if slot is None:
                return None
            if slot.key in sentences:
                text, cited = sentences[slot.key]
                return {"text": text, "kind": "company", "facts": cited, "by": "ai"}
            return {"text": template_sentence(slot, config), "kind": "company", "facts": [f.id for f in slot.facts], "by": "template"}
        if kind == "offer":
            return plain(config.offer_texts[key], "offer") if launch or not key.startswith("launch") else None
        if kind == "persona_offer":
            return plain(config.offer_texts[persona.offer[int(key)]], "offer")
        if kind == "text":
            return plain(config.texts[key], "frame")
        return plain({"persona_intro": persona.intro, "persona_value": persona.value, "persona_question": persona.question, "persona_short": persona.short,
                      "persona_followup": persona.followup, "persona_ask": persona.ask, "persona_invite": persona.invite}.get(name) or config.texts[name],
                     "persona" if name.startswith("persona") else "closing")

    def build(channel: str, number: int, step: Step, slot: Slot | None) -> Draft:
        paragraphs: list[list[dict[str, object]]] = []
        said: set[str] = set()
        for names in config.messages[channel][step.purpose]:
            found = [p for name in names if (p := part(name, slot)) and str(p["text"]) not in said]
            said.update(str(p["text"]) for p in found)
            for n, p in enumerate(found):
                p["text"] = _cased(str(p["text"]), config.words, small=len(paragraphs) == 1 and n == 0)
            if found:
                paragraphs.append(found)
        subject = persona.subject[("introduction", "value", "invitation").index(step.purpose)].format(**common) if channel == "email" else None
        return Draft(channel, number, step, subject, paragraphs)

    drafts = []
    for channel, settings in config.channels.items():
        for number, step in enumerate(settings.steps, start=1):
            if only and only != (channel, number):
                continue
            slot = by_key.get(f"{channel}-{number}")
            draft = build(channel, number, step, slot)
            if len(draft.body) > step.max_chars and slot and slot.key in sentences:  # the shorter template instead
                sentences = {k: v for k, v in sentences.items() if k != slot.key}
                draft = build(channel, number, step, slot)
            while len(draft.body) > step.max_chars and slot and len(slot.facts) > 1:
                slot = Slot(slot.channel, slot.number, slot.purpose, slot.facts[:-1])
                draft = build(channel, number, step, slot)
            if len(draft.body) > step.max_chars:
                draft = build(channel, number, step, None)
                draft.problems.append("The sentence about the company did not fit into the length limit.")
            drafts.append(draft)
    return drafts


def write(
    facts: Sequence[CompanyFact], *, company: str, city: str, persona_key: str, persona_words: str, config: OutreachConfig, offer: Mapping[str, str],
    provider: Callable[[], AIProvider] | None, variant: int = 0, only: tuple[str, int] | None = None,
) -> tuple[list[Draft], str | None]:
    """(the drafts, why the model was not used). Without a provider or an answer the same drafts are written from templates."""
    slots = plan_slots(facts, config.personas[persona_key], config, variant)
    if only:
        slots = [s for s in slots if (s.channel, s.number) == only]
    good: dict[str, tuple[str, list[str]]] = {}
    refused: dict[str, str] = {}
    problem = None
    # A town, a way of working or a way of eating leaves the model nothing to add, and quoting the page about it reads badly.
    asked = [s for s in slots if s.facts[0].kind.split(":")[0] not in _TEMPLATE_ONLY]
    if provider is not None and asked:
        try:
            good, refused = ask_model(asked, persona_words, config.personas[persona_key].cares_about, provider(), config, seed=7 + variant)
        except AIError as exc:
            problem = exc.message
    drafts = compose(facts, company=company, city=city, persona_key=persona_key, config=config, offer=offer, slots=slots, sentences=good, only=only)
    for draft in drafts:
        if reason := refused.get(f"{draft.channel}-{draft.number}"):
            draft.problems.append(reason)
    return drafts, problem
