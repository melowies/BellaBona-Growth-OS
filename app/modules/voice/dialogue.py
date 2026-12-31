"""The steps of the call. Code decides what happens next; the model never does.

An objection or a question can come at any step and in any order: it is answered, and the open question is asked again.
A clear refusal ends the call at once, wherever it comes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from app.modules.voice import when, when_en
from app.modules.voice.config import INTENTS, OBJECTIONS, VoiceConfig

MAX_UNCLEAR = 3
READERS = {"de": when, "en": when_en}  # who reads and says days, times and numbers


@dataclass(frozen=True)
class Reading:
    """What the prospect meant. `answer` is a checked sentence of the model, `topic` a prepared answer."""

    intent: str = "unclear"  # one of INTENTS, "yes", "no", "question", "statement" or "unclear"
    kind: str | None = None  # tasting or demo
    topic: str | None = None
    answer: str | None = None
    by: str = "rules"


@dataclass
class CallState:
    step: str = "consent"
    kind: str | None = None
    day: date | None = None
    at: time | None = None
    people: int | None = None
    objections: list[str] = field(default_factory=list)
    unclear: int = 0
    result: str | None = None  # booked, callback, refused, no_consent, unclear

    @property
    def appointment(self) -> datetime | None:
        return datetime.combine(self.day, self.at) if self.day and self.at else None


def read_by_rules(text: str, config: VoiceConfig) -> Reading:
    words = config.answer_words
    kind = next((k for k in ("tasting", "demo") if words[k].search(text)), None)
    for intent in INTENTS:
        if config.rules[intent].search(text):
            return Reading(intent, kind)
    if words["question"].search(text):
        return Reading("question", kind)
    # "Nein, das passt nicht" contains both; a no is never read as a yes.
    if words["no"].search(text):
        return Reading("no", kind)
    if words["yes"].search(text):
        return Reading("yes", kind)
    return Reading("statement" if kind else "unclear", kind)


class Dialogue:
    def __init__(self, config: VoiceConfig, offer: dict[str, str], today: date) -> None:
        self.config, self.today, self.words = config, today, READERS[config.language]
        self._slots = first, second = when.proposals(config.booking, today)
        self._values = offer | {
            "slot_1": self.words.say_slot(first), "slot_2": self.words.say_slot(second),
            "first_hour": self.words.say_hour(config.booking.first_hour), "last_hour": self.words.say_hour(config.booking.last_hour)}

    def _say(self, text: str, **values: str) -> str:
        return text.format(**(self._values | values))

    def _choice(self, text: str) -> int | None:
        """"The first one" or "the second one" of the two offered times."""
        match = self.words.CHOICE.search(text)
        return (match.lastindex or 1) % 2 ^ 1 if match else None

    def appointment_words(self, state: CallState) -> str:
        at = state.appointment
        return self.words.say_appointment(self.config.appointment_names[state.kind or "tasting"], at) if at else ""

    def ask(self, state: CallState, *, again: bool = False) -> str:
        if state.step == "when" and state.day and not state.at:
            return self._say(self.config.phrases["which_time"], day=self.words.say_day(state.day))
        if state.step == "when" and state.at and not state.day:
            return self._say(self.config.phrases["which_day"], time=self.words.say_time(state.at))
        text = (self.config.again.get(state.step) if again else None) or self.config.steps[state.step]
        return self._say(text, appointment=self.appointment_words(state))

    def answer(self, key: str) -> str:
        return self._say(self.config.answers[key])

    def needs_model(self, state: CallState, text: str, reading: Reading) -> bool:
        """Only what no rule explains: a question, or words that do not answer the open question."""
        if reading.intent == "question":
            return not self._takes(state, text)
        return reading.intent == "unclear" and state.step != "lunch" and not self._takes(state, text)

    def _takes(self, state: CallState, text: str) -> bool:
        if state.step == "people":
            return self.words.read_people(text) is not None
        if state.step == "when" and self._choice(text) is not None:
            return True
        return state.step in ("offer", "when", "confirm") and (self.words.read_day(text, self.today) is not None or self.words.read_time(text) is not None)

    # ------------------------------------------------------------------ one turn
    def reply(self, state: CallState, text: str, reading: Reading) -> str:
        """Changes the state and returns what the agent says. The call is over once `state.result` is set."""
        intent = reading.intent
        if intent == "refusal" and reading.by == "ai" and state.step != "callback":  # only the model thinks so: ask instead of hanging up
            return self._go(state, "callback")
        if intent == "refusal":
            return self._end(state, "no_consent" if state.step == "consent" else "refused")
        if intent == "repeat":
            return self.ask(state)
        if intent == "callback" and state.step != "callback":
            return self._end(state, "callback")
        answered = self._answered(state, text, reading)
        if state.step == "consent":
            return self._consent(state, reading, answered)
        if reading.kind:
            state.kind = reading.kind
        moved = self._advance(state, text, reading, answered is not None)
        if state.result:
            return moved or ""
        if answered is None and moved is None:
            state.unclear += 1
            if state.unclear >= MAX_UNCLEAR:
                return self._end(state, "unclear")
            return f"{self._say(self.config.phrases['unclear'])} {self.ask(state, again=True)}"
        state.unclear = 0
        return " ".join(p for p in (answered, moved if moved is not None else self.ask(state, again=True)) if p)

    def _answered(self, state: CallState, text: str, reading: Reading) -> str | None:
        if reading.intent in OBJECTIONS:
            state.objections += [o for o in OBJECTIONS if self.config.rules[o].search(text) and o not in state.objections]
            both = [o for o in OBJECTIONS if self.config.rules[o].search(text)] or [reading.intent]
            return " ".join(self.answer(o) for o in both)
        if reading.intent == "identity":
            return self.answer("identity")
        if reading.answer:
            return reading.answer
        if reading.topic in self.config.answers:
            return self.answer(str(reading.topic))
        if reading.intent == "question" and not self._takes(state, text):
            return self._say(self.config.phrases["no_answer_known"])
        return None

    def _consent(self, state: CallState, reading: Reading, answered: str | None) -> str:
        if answered:
            return f"{answered} {self.ask(state, again=True)}"
        if reading.intent == "no":
            return self._end(state, "no_consent")
        if reading.intent == "yes":
            return f"{self._say(self.config.phrases['thanks'])} {self._go(state, 'lunch')}"
        state.unclear += 1
        if state.unclear >= MAX_UNCLEAR:
            return self._end(state, "unclear")
        return f"{self._say(self.config.phrases['unclear'])} {self.ask(state, again=True)}"

    def _advance(self, state: CallState, text: str, reading: Reading, answered: bool) -> str | None:
        """The next words if the open question was answered, otherwise None."""
        phrases, intent, step = self.config.phrases, reading.intent, state.step
        if step == "lunch":
            if intent == "canteen" or not answered and len(text.split()) > 1 or intent in ("yes", "no"):
                return self._go(state, "people") if answered else f"{self._say(phrases['thanks'])} {self._go(state, 'people')}"
        elif step == "people":
            if intent not in OBJECTIONS and (people := self.words.read_people(text)):
                state.people = people
                return f"{self._say(phrases['thanks_people'])} {self._go(state, 'offer')}"
            if not answered and len(text.split()) > 1 and intent in ("no", "yes"):  # "Das weiß ich nicht genau"
                return self._go(state, "offer")
        if answered and not reading.kind and not self._takes(state, text):
            return None
        if step in ("lunch", "people") and reading.kind and intent not in ("question", "no"):
            return self._time(state, text)
        if step == "offer":
            if intent == "no" and not self._takes(state, text):
                return self._go(state, "callback")
            if state.kind and (reading.kind or self._takes(state, text)):
                return self._time(state, text)
            if self._takes(state, text):  # a time without a type: note it, then ask for the type
                state.day, state.at = self.words.read_day(text, self.today), self.words.read_time(text)
                return self.ask(state)
            return self.ask(state) if intent == "yes" else None
        if step == "when":
            if intent == "no" and not self._takes(state, text):
                return self._go(state, "callback")
            return self._time(state, text) if self._takes(state, text) or reading.kind or intent == "yes" else None
        if step == "confirm":
            if self._takes(state, text):
                return self._time(state, text)
            if intent == "yes":
                return self._end(state, "booked")
            if reading.kind:
                return self.ask(state)
            if intent == "no":
                state.day = state.at = None
                return self._go(state, "when", again=True)
            return None
        if step == "callback":
            return self._end(state, "callback" if intent in ("yes", "callback") else "refused") if intent in ("yes", "no", "callback") else None
        return None

    def _time(self, state: CallState, text: str) -> str:
        day, at = self.words.read_day(text, self.today), self.words.read_time(text)
        if state.step == "when" and not day and not at and (choice := self._choice(text)) is not None:
            chosen = self._slots[choice]
            day, at = chosen.date(), chosen.time()
        if day and self.words.names_weekday_only(text):
            slot = next((s for s in self._slots if s.weekday() == day.weekday()), None)
            if slot and state.step == "when" and (at is None or at == slot.time()):  # "Dienstag passt" accepts what was offered
                day, at = slot.date(), slot.time()
            elif day.weekday() < 5 and not when.is_open(day, None, self.config.booking, self.today):
                day += timedelta(days=7)
        day, at = day or state.day, at or state.at
        state.step = "when"
        if (day and not when.is_open(day, at, self.config.booking, self.today)) or (at and not self._hour_open(at)):
            state.day = state.at = None
            return f"{self._say(self.config.phrases['bad_time'])} {self.ask(state, again=True)}"
        state.day, state.at = day, at
        return self._go(state, "confirm" if day and at else "when")

    def _hour_open(self, at: time) -> bool:
        return time(self.config.booking.first_hour) <= at <= time(self.config.booking.last_hour)

    def _go(self, state: CallState, step: str, *, again: bool = False) -> str:
        state.step = step
        return self.ask(state, again=again)

    def _end(self, state: CallState, result: str) -> str:
        state.result = result
        return self._say(self.config.close[result], appointment=self.appointment_words(state))
