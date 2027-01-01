"""The steps of the call. Code decides what happens next; the model never does.

An objection or a question can come at any step and in any order: it is answered, and the open question is asked again.
A clear refusal ends the call at once, wherever it comes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta

from app.modules.voice import when, when_en
from app.modules.voice.config import INTENTS, OBJECTIONS, SPECIFIC, VoiceConfig

MAX_UNCLEAR = 3
BEFORE_THE_CALL = ("consent",)  # nothing about sales has been said yet
ABOUT_LUNCH = ("canteen", "canteen_price", "quality", "variety", "closed_days", "satisfied")  # these also say how lunch works today
_MIXED = re.compile(r"\b(?:ja|yes|yeah)\b.*\b(?:nein|nee|no|nope)\b(?! problem| worries| objection)", re.IGNORECASE | re.DOTALL)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_NEVER = re.compile(r"\b(?:never|not|nie|niemals|nicht)\b|\bno more\b", re.IGNORECASE)
_MONEY = re.compile(r"€|\beuros?\b", re.IGNORECASE)
_SOMETIMES = re.compile(r"\b(?:sometimes|occasionally|now and then|rarely|often|some days|manchmal|gelegentlich|ab und zu|hin und wieder|selten|oft|kommt vor)\b", re.IGNORECASE)
# "Actually we're only twenty": a headcount taken back, said without the word "people".
_CORRECTED = re.compile(
    r"\b(?:only|just|we are|we're|there are|team of|i meant|more like|nur|sind wir|wir sind|es sind|sind es|team von|eher so)\b|\bzu \w+t\b", re.IGNORECASE)
_NOT_PEOPLE = re.compile(r"\b(?:minutes?|minuten|percent|prozent|o'clock|uhr|am|pm|weeks?|wochen?|days?|tagen?)\b|€|\beuros?\b", re.IGNORECASE)
_PEOPLE_WORDS = re.compile(r"people|employees|staff|colleagues|persons|leute|mitarbeit|personen|beschäftigte|kolleg", re.IGNORECASE)
# Parts of a sentence that can mean different things. "Hundred and twenty" and "5. Januar" stay whole.
_PART = re.compile(
    r"(?<!\d)\.(?=\s|$)|[!?;]|,(?=\s)|\b(?:aber|denn|weil|but|because)\b|\bund (?=(?:wir|viele|einige|die|das|der|es|sie|ihr\w*)\b)"
    r"|\band (?=(?:we|many|some|half|most|the|it|they|your)\b)", re.IGNORECASE)
# "The office is empty on Fridays, because ...": what happens every week is no day for an appointment.
_EVERY_WEEK = re.compile(r"\b(?:mon|tues|wednes|thurs|fri)days\b|\b(?:mon|diens|donners|frei)tags\b|\bmittwochs\b", re.IGNORECASE)
# "120, half of them at home": the number may be the whole staff, so it is not taken as the number on site.
_SHARE = re.compile(r"hälfte|drittel|viertel|prozent|%|die meisten|\bhalf\b|\bthird\b|\bquarter\b|percent|\bmost\b", re.IGNORECASE)
_ON_SITE = re.compile(r"vor ort|im büro|\bda\b|\bhier\b|on.?site|in the office|\bhere\b", re.IGNORECASE)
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
    sceptical: bool = False
    result: str | None = None  # booked, callback, refused, no_consent, unqualified, unclear
    reason: str | None = None  # why unqualified: size or no_company
    large: bool = False  # said to be above the minimum, without a number
    resume: str | None = None  # the step to go back to after a check
    recording: bool = False  # agreed before the call; the prospect can withdraw it
    follow_up: str | None = None  # the objection whose own question is waiting for an answer
    hesitated: bool = False  # could not decide once already
    deferred: bool = False  # a question was passed on to a colleague already

    @property
    def appointment(self) -> datetime | None:
        return datetime.combine(self.day, self.at) if self.day and self.at else None


def besides(text: str, config: VoiceConfig) -> str:
    """What is said apart from a specific objection. "Closed on Fridays" is no appointment, "three dishes" no headcount, "tastes bad" no tasting."""
    parts = [p.strip() for p in _PART.split(text) if p.strip()]
    rest = [p for p in parts if not any(config.rules[o].search(p) for o in SPECIFIC)]
    return "" if len(rest) == len(parts) else ", ".join(p for p in rest if not _EVERY_WEEK.search(p))


def objections_in(text: str, config: VoiceConfig) -> list[str]:
    """At most two, in the order they are answered. A specific one replaces the plain canteen, a complaint replaces being satisfied."""
    found = [o for o in SPECIFIC if config.rules[o].search(text)]
    if not found:
        return [o for o in ("canteen", "price") if config.rules[o].search(text)]
    if len(found) > 1 and "satisfied" in found:
        found.remove("satisfied")
    return [found[0], "price"] if config.rules["price"].search(besides(text, config)) else found[:2]


def read_by_rules(text: str, config: VoiceConfig) -> Reading:
    words = config.answer_words
    kind = next((k for k in ("tasting", "demo") if words[k].search(text)), None)
    for intent in INTENTS:
        if config.rules[intent].search(text):
            # "We have a canteen, we don't need this" is the canteen objection, not the end of the call.
            if intent == "refusal" and config.rules["canteen"].search(text) and not config.rules[intent].search(words["soft_no"].sub(" ", text)):
                continue
            if intent in SPECIFIC:
                rest = besides(text, config)
                kind = next((k for k in ("tasting", "demo") if words[k].search(rest)), None)
            return Reading(intent, kind)
    if words["agree"].search(text):  # "Why not", "By all means": a yes that looks like a question or a no
        return Reading("yes", kind)
    if words["question"].search(text):
        return Reading("question", kind, next((key for key, pattern in config.topics.items() if pattern.search(text)), None))
    if _MIXED.search(text):  # "Ja, ja, no": neither one nor the other
        return Reading("unclear", kind)
    # "Nein, das passt nicht" contains both; a no is never read as a yes.
    if words["no"].search(text):
        return Reading("no", kind)
    if words["yes"].search(text):
        return Reading("yes", kind)
    return Reading("statement" if kind else "unclear", kind)


class Dialogue:
    def __init__(self, config: VoiceConfig, offer: dict[str, str], today: date, minimum: int = 50) -> None:
        self.config, self.today, self.words, self.minimum = config, today, READERS[config.language], minimum
        self._slots = first, second = when.proposals(config.booking, today)
        self._values = offer | {"minimum": str(minimum),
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
        return self._say(text, appointment=self.appointment_words(state), people=str(state.people or ""))

    def not_understood(self, state: CallState) -> str:
        """Asks again, in other words. Nothing is taken from what was heard; the third time in a row ends the call."""
        state.unclear += 1
        if state.unclear >= MAX_UNCLEAR:
            return self._end(state, "unclear")
        return f"{self._say(self.config.phrases['unclear'])} {self.ask(state, again=True)}"

    def answer(self, key: str) -> str:
        return self._say(self.config.answers[key])

    def needs_model(self, state: CallState, text: str, reading: Reading) -> bool:
        """Only for a question no rule answers, or a sentence the rules and the open question can do nothing with."""
        if reading.intent == "question":
            return not reading.topic and not self._asks_for_times(state, text) and not self._takes(state, text)
        if reading.intent != "unclear" or state.step in (*BEFORE_THE_CALL, "company") or len(text.split()) < 3:
            return False
        trial = replace(state, objections=list(state.objections), unclear=0)
        self.reply(trial, text, reading)
        return trial.unclear == 1  # the agent would only say that it did not understand

    def _asks_for_times(self, state: CallState, text: str) -> bool:
        """"What times do you have?" is answered with the two times the agent can really offer."""
        return bool(self.config.answer_words["availability"].search(text)) and not self._takes(state, text)

    def _detail(self, state: CallState, text: str) -> bool:
        """Whether an answer to an objection's question also carries a day, a time or a number of people."""
        if (self.words.read_day(text, self.today) is not None and not self._names_days(state, text)) or self._choice(text) is not None:
            return True
        if state.follow_up != "price" and self.words.read_time(text) is not None:  # "around nine" is a budget there
            return True
        people = self.words.read_people(text)
        return bool(people) and (people >= 30 or bool(_PEOPLE_WORDS.search(text)))

    def _names_days(self, state: CallState, text: str) -> bool:
        """"Yes, on Fridays" answers which days matter, as long as no appointment is being discussed."""
        return state.follow_up in ("canteen", "satisfied") and state.step in ("lunch", "people") and self.words.read_day(text, self.today) is not None

    def _people(self, text: str) -> int | None:
        """The number on site, or None if there is none or the words leave open on which side of the minimum it lies."""
        found = self.words.read_headcount(text)
        if not found or found.low < self.minimum <= found.high:
            return None
        if found.high < self.minimum:
            return found.high
        return found.low - 1 if found.under and found.low == self.minimum else found.low

    def _unsure_size(self, text: str) -> bool:
        """"Between 40 and 60", "a few dozen", "500 worldwide": a number, but not one to decide on."""
        return self.words.read_headcount(text) is not None and self._people(text) is None

    def _takes(self, state: CallState, text: str) -> bool:
        if state.step in ("people", "size"):
            return self.words.read_people(text) is not None
        if state.step == "when" and (self._choice(text) is not None or self._rough_time(state, text) is not None):
            return True
        return state.step in ("offer", "when", "confirm") and (self.words.read_day(text, self.today) is not None or self.words.read_time(text) is not None)

    # ------------------------------------------------------------------ one turn
    def reply(self, state: CallState, text: str, reading: Reading) -> str:
        """Changes the state and returns what the agent says. The call is over once `state.result` is set."""
        intent = reading.intent
        follow = state.follow_up
        said = self._apart(text, intent)  # days, times and numbers inside an objection are not answers
        detail = bool(follow) and self._detail(state, said)
        if self._names_days(state, said) and not detail and intent in ("unclear", "statement"):
            intent = "yes"
        state.follow_up = None
        unrecorded = bool(self.config.answer_words["no_recording"].search(text))
        if unrecorded:
            state.recording = False
        if intent == "refusal":
            # Ending before the call has begun is no statement about lunch, unless they also say they want no contact.
            unasked = state.step in BEFORE_THE_CALL and not self.config.answer_words["no_contact"].search(text)
            return self._end(state, "no_consent" if unasked else "refused")
        if intent == "repeat":
            return self.ask(state)
        if intent == "callback" and state.step != "callback":
            return self._end(state, "callback")
        if unrecorded:
            noted = self._say(self.config.phrases["not_recorded"])
            if state.step == "consent" and self.config.answer_words["yes"].search(text):  # "Yes, but do not record"
                state.unclear = 0
                return f"{noted} {self._go(state, 'lunch')}"
            return f"{noted} {self.ask(state, again=True)}"
        if (aside := self._aside(state, text, reading, follow)) is not None:
            return aside
        if intent in SPECIFIC and state.step != "consent":
            return self._specific(state, text, said, reading, follow)
        if state.step != "consent" and (checked := self._qualify(state, text, reading)) is not None:
            return checked
        unsure = bool(self.config.answer_words["hesitant"].search(text))
        if follow == "satisfied" and intent == "no" and not (detail or reading.kind or unsure):
            return self._end(state, "refused")  # an addition was offered once: no means no
        answered = self._answered(state, text, reading)
        if state.step == "lunch" and answered is None and self._said_headcount(state, text):
            state.unclear = 0  # a number of people was understood: say so, and ask about lunch again
            return f"{self._say(self.config.phrases['noted'])} {self.ask(state, again=True)}"
        if state.step == "consent":
            return self._consent(state, reading, answered, text)
        # "Still too expensive" after the budget question is the objection again, not an answer to it.
        again = follow == "price" == intent and not (_MONEY.search(text) or re.search(r"\d", self.words.digits(text)))
        if follow and not again and not detail and not reading.kind and not reading.answer and intent in ("yes", "no", "unclear", "statement", follow):
            # "About nine euros" answers the budget question, "sometimes" the question about closed canteen days.
            budget = follow == "price" and bool(_MONEY.search(text))
            if follow == "satisfied" and (unsure or intent == "yes"):
                state.unclear = 0
                return f"{self._say(self.config.phrases['noted' if unsure else 'noted_price'])} {self.ask(state, again=True)}"
            if follow == "canteen" and intent in ("unclear", "statement") and _SOMETIMES.search(text):
                intent = "yes"
            if intent in ("unclear", "statement") and not budget and self.words.read_people(text) is None and not self.config.answer_words["lunch"].search(text):
                state.follow_up = follow
                return self.not_understood(state)
            state.unclear = 0
            key = "noted_price" if follow == "price" else "noted_yes" if intent == "yes" else "noted_canteen_no" if intent == "no" else "noted"
            return f"{self._say(self.config.phrases[key])} {self.ask(state, again=True)}"
        if reading.kind:
            state.kind = reading.kind
        moved = self._advance(state, text, reading, answered is not None)
        if state.result:
            return moved or ""
        if answered is None and moved is None:
            # The open question about lunch is never asked a third time: a second full sentence is taken as heard,
            # and the size of the office, which decides everything, is asked instead. Nothing is concluded from it.
            if state.step == "lunch" and state.unclear and len(text.split()) >= 3 and intent != "question":
                state.unclear = 0
                return f"{self._say(self.config.phrases['ack'])} {self._sized(state)}"
            return self.not_understood(state)
        state.unclear = 0
        if answered and answered.endswith("?"):  # the answer asks something itself: one question at a time
            if not reading.kind and not self._takes(state, text):
                state.follow_up = reading.intent
                return answered
            answered = self._statements(answered)
        return " ".join(p for p in (answered, moved if moved is not None else self.ask(state, again=True)) if p)

    def _apart(self, text: str, intent: str) -> str:
        if intent not in SPECIFIC:
            return text
        rest = besides(text, self.config)
        if intent != "hybrid" or _ON_SITE.search(rest) or self.words.read_headcount(rest) is None:
            return rest
        at_home = len(re.findall(r"\d+", self.words.digits(text))) > len(re.findall(r"\d+", self.words.digits(rest)))  # "120, 40 of them at home"
        return "" if at_home or _SHARE.search(text) else rest

    def _specific(self, state: CallState, text: str, said: str, reading: Reading, follow: str | None) -> str:
        """Answers an objection that names what is wrong, takes what else was said, and asks the open question."""
        intent, step, known = reading.intent, state.step, reading.intent in state.objections
        if intent == "satisfied" and known and reading.by != "ai":  # an addition was offered once: there is no second attempt
            if follow == "satisfied":
                return self._end(state, "refused")
            state.day = state.at = None
            return f"{self.answer('satisfied_again')} {self._go(state, 'callback')}"
        answered = self._answered(state, text, reading) or ""
        plain = read_by_rules(said, self.config)
        if step not in ("size", "rough", "company") or self._settles(said, plain):
            if (checked := self._qualify(state, said, plain)) is not None:
                return checked if state.result else f"{self._statements(answered)} {checked}"
        state.unclear = 0
        if intent == "hybrid" and reading.by != "ai" and not known and step in ("offer", "when", "confirm") and _SHARE.search(text):
            state.people, state.large = None, False  # was that the number on site, or everybody?
            return f"{answered} {self._go(state, 'people', again=True)}"
        if reading.kind:
            state.kind = reading.kind
        if step == "confirm" and plain.intent == "no" and not self._takes(state, said):  # "No, the canteen is closed that day"
            state.day = state.at = None
            return f"{self._statements(answered)} {self._go(state, 'when', again=True)}"
        moved = self._advance(state, said, reading, True)
        if state.result:
            return moved or ""
        if answered.endswith("?"):
            asked = "satisfied" if intent == "satisfied" else "price"  # only these two ask something themselves
            # A "no" to the satisfied question ends the call, so it is not asked on the model's reading alone.
            waits = asked == "price" or step in ("lunch", "people") and reading.by != "ai"
            if not reading.kind and not self._takes(state, said) and waits:
                state.follow_up = asked
                return answered
            answered = self._statements(answered)
        return f"{answered} {moved if moved is not None else self.ask(state, again=True)}"

    def _settles(self, said: str, plain: Reading) -> bool:
        """Whether the rest of the sentence answers a question about the size or the company."""
        words = self.config.answer_words
        return plain.intent in ("yes", "no") or self.words.read_headcount(said) is not None or any(words[k].search(said) for k in ("more", "fewer", "dont_know"))

    @staticmethod
    def _statements(text: str) -> str:
        return " ".join(s for s in _SENTENCE.split(text) if not s.endswith("?"))

    def _said_headcount(self, state: CallState, text: str) -> bool:
        """Only a number of people, with nothing about lunch in it."""
        people = self._people(text)
        return bool(people) and people == state.people and bool(_PEOPLE_WORDS.search(text)) and not self.config.answer_words["lunch"].search(text)

    def _aside(self, state: CallState, text: str, reading: Reading, follow: str | None) -> str | None:
        """What people say on a phone that answers no question: a mailbox, "one moment", "not my area". None if none of it."""
        words, phrases, step = self.config.answer_words, self.config.phrases, state.step
        if step in ("consent", "lunch") and words["voicemail"].search(text):
            return self._end(state, "voicemail")
        if step != "consent" and words["existing"].search(text):  # never a second booking beside the first
            state.unclear = 0
            if step == "callback" and state.reason == "existing":
                return f"{self._say(phrases['noted'])} {self.ask(state)}"
            state.reason, state.step = "existing", "callback"
            state.day = state.at = None
            return self._say(phrases["existing"])
        if step in ("offer", "when", "confirm") and words["no_appointment"].search(text):
            state.day = state.at = None
            return self._go(state, "callback")
        if self._takes(state, text) or reading.kind:
            return None
        short = len(text.split()) <= 9 and reading.intent not in SPECIFIC
        if short and words["back"].search(text):
            state.unclear, state.follow_up = 0, follow
            return f"{self._say(phrases['back'])} {self.ask(state, again=True)}"
        if short and words["hold"].search(text):
            state.unclear, state.follow_up = 0, follow
            return self._say(phrases["hold"])
        if words["told"].search(text) and reading.intent not in SPECIFIC:
            state.unclear = 0
            return f"{self._say(phrases['sorry'])} {self.ask(state, again=True)}"
        if words["sceptic"].search(text) and reading.intent not in OBJECTIONS and follow != "satisfied":
            key, state.sceptical, state.unclear = "sceptic_again" if state.sceptical else "sceptic", True, 0
            return f"{self._say(phrases[key])} {self.ask(state, again=True)}"
        # Somebody else is responsible, or wants it in writing: agreed as a follow-up, never as an appointment.
        for key in ("wrong_contact", "send_info"):
            if step in ("lunch", "people", "rough", "offer", "callback") and words[key].search(text) and reading.intent not in OBJECTIONS:
                if step == "callback" and state.reason == key:  # told twice: noted, and the same question again
                    named = key == "wrong_contact" and words["referral"].search(text)
                    return f"{self._say(phrases['noted_contact' if named else 'noted'])} {self.ask(state)}"
                state.reason, state.unclear, state.step = key, 0, "callback"
                return self._say(phrases[key])
        if follow or reading.intent in OBJECTIONS:
            return None
        if step == "callback" and state.reason == "wrong_contact" and words["referral"].search(text) and not words["yes"].search(text) and not words["no"].search(text):
            state.unclear = 0
            return f"{self._say(phrases['noted_contact'])} {self.ask(state)}"
        if step in ("offer", "when", "confirm") and words["approval"].search(text):  # somebody else has to agree
            state.unclear, state.hesitated = 0, True
            return f"{self._say(phrases['approval'])} {self.ask(state, again=True)}"
        if step in ("lunch", "people", "rough") and words["decline"].search(text) and self.words.read_people(text) is None:
            return self._end(state, "refused")
        if step == "callback" and words["hesitant"].search(text):
            state.unclear += 1  # asked again, but not for ever
            if state.unclear >= MAX_UNCLEAR:
                return self._end(state, "unclear")
            return f"{self._say(phrases['noted'])} {self.ask(state)}"
        if step in ("offer", "when", "confirm") and words["hesitant"].search(text):
            state.unclear = 0
            if state.hesitated:
                return self._go(state, "callback")
            state.hesitated = True
            if step == "offer":
                return self._say(phrases["offer_help"])
            return f"{self._say(phrases['hesitant'])} {self.ask(state, again=True)}"
        return None

    def _answered(self, state: CallState, text: str, reading: Reading) -> str | None:
        if reading.intent in OBJECTIONS:
            seen = set(state.objections)
            both = objections_in(text, self.config) or [reading.intent]
            # The canteen is noted for the CRM, even if the reply is about something more specific.
            named = [*both, "canteen"] if self.config.rules["canteen"].search(text) else both
            state.objections += [o for o in dict.fromkeys(named) if o not in seen]
            if "price" in both and self.config.answer_words["price_range"].search(text):
                both[both.index("price")] = "price_range"
            answers = [self.answer(f"{o}_again" if o in seen else o) for o in both]  # never the same reply twice
            return " ".join([*(self._statements(a) for a in answers[:-1]), answers[-1]])
        if reading.intent == "identity":
            return self.answer("identity")
        if self._asks_for_times(state, text):
            # From the offer on, the open question itself names the times.
            return None if state.step in ("offer", "when", "confirm") else self._say(self.config.phrases["slots"])
        if reading.answer:
            return reading.answer
        if reading.topic in self.config.answers:
            return self.answer(str(reading.topic))
        if reading.intent == "question" and not self._takes(state, text):
            key, state.deferred = "no_answer_again" if state.deferred else "no_answer_known", True
            return self._say(self.config.phrases[key])
        return None

    def _consent(self, state: CallState, reading: Reading, answered: str | None, text: str) -> str:
        if answered:
            return f"{self._statements(answered)} {self.ask(state, again=True)}"
        if reading.intent == "no":
            return self._end(state, "no_consent")
        if reading.intent == "yes":
            state.unclear = 0
            return f"{self._say(self.config.phrases['start'])} {self._go(state, 'lunch')}"
        if self.config.answer_words["hesitant"].search(text):
            state.unclear += 1  # reassured and asked again, but not for ever
            if state.unclear < MAX_UNCLEAR:
                return f"{self._say(self.config.phrases['consent_easy'])} {self.ask(state, again=True)}"
            return self._end(state, "no_consent")
        return self.not_understood(state)

    def _advance(self, state: CallState, text: str, reading: Reading, answered: bool) -> str | None:
        """The next words if the open question was answered, otherwise None."""
        phrases, intent, step = self.config.phrases, reading.intent, state.step
        if step in ("offer", "when", "confirm") and self._asks_for_times(state, text):
            state.day = state.at = None
            return self._go(state, "when")
        if step == "lunch":
            described = bool(self.config.answer_words["lunch"].search(text))
            if not (intent in ABOUT_LUNCH or described or reading.kind and intent != "question"):
                return None  # words that say nothing about lunch are asked again
            ack = "" if answered else f"{self._say(phrases[self._lunch_ack(text)])} "
            self._note_time(state, text, reading)
            return ack + self._sized(state)
        if step == "people":
            people = self._people(text)
            if people and (intent not in OBJECTIONS or intent == "hybrid" or intent in SPECIFIC and (people >= 30 or _PEOPLE_WORDS.search(text))):
                state.people = people
                self._note_time(state, text, reading)
                return self._sized(state)
            if intent not in OBJECTIONS and self._unsure_size(text):
                return self._go(state, "rough")
            if not answered and self.config.answer_words["dont_know"].search(text):
                return self._go(state, "rough")
            return None
        if answered and not reading.kind and not self._takes(state, text):
            return None
        if step == "offer":
            if not reading.kind and (pick := self._choice(text)) is not None:  # "the second one": of tasting and demo
                state.kind = ("tasting", "demo")[pick]
                return self._go(state, "when")
            if intent == "no" and not self._takes(state, text):
                return self._go(state, "callback")
            if state.kind and (reading.kind or self._takes(state, text)):
                return self._time(state, text)
            if self._takes(state, text):  # a time without a type: note it, then ask for the type
                state.day, state.at = self.words.read_day(text, self.today), self.words.read_time(text)
                return self.ask(state)
            return self.ask(state, again=True) if intent == "yes" else None
        if step == "when":
            if intent == "no" and not self._takes(state, text):
                return self._go(state, "callback")
            if intent == "yes" and not (reading.kind or self._takes(state, text) or state.day or state.at):
                return self._say(phrases["which_slot"])
            if not (self._takes(state, text) or reading.kind or state.day or state.at) and self.config.answer_words["any_time"].search(text):
                return self._say(phrases["which_slot"])  # "next week", "whenever": the two real times are offered
            return self._time(state, text) if self._takes(state, text) or reading.kind or intent == "yes" else None
        if step == "confirm":
            if self._takes(state, text):
                if self._agrees(state, text, reading):  # "Tuesday at 12 works for us" repeats what was offered
                    return self._end(state, "booked")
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

    def _lunch_ack(self, text: str) -> str:
        """A short sentence that shows what was understood, or a neutral one if the answer also says "not"."""
        if self.config.answer_words["no"].search(text):
            return "ack"
        return next((key for key in ("ack_own", "ack_order", "ack_provider", "ack_out") if self.config.answer_words[key].search(text)), "ack")

    def _sized(self, state: CallState) -> str:
        """Where the call goes once lunch is described: nothing is offered before the size of the office is known to fit."""
        if state.people is None and not state.large:
            return self._go(state, "people")
        if state.people is not None and state.people < self.minimum:
            return self._go(state, "size")
        words = self._say(self.config.phrases["thanks_people"], people=str(state.people)) + " " if state.people else ""
        if state.kind and state.day and state.at:  # day and time were said in passing: only to be confirmed
            return words + self._go(state, "confirm")
        return words + self._go(state, "when" if state.kind else "offer")

    def _note_time(self, state: CallState, text: str, reading: Reading) -> None:
        """A day and a time said before they were asked for are kept, if an appointment is possible then."""
        day, at = self.words.read_day(text, self.today), self.words.read_time(text)
        if not reading.kind:  # a day alone may be about something else: "the canteen is closed on Fridays"
            return
        state.kind = reading.kind
        if day and when.is_open(day, at, self.config.booking, self.today) and (at is None or self._hour_open(at)):
            state.day, state.at = day, at

    def _qualify(self, state: CallState, text: str, reading: Reading) -> str | None:
        """No company, or too few people: checked once with the prospect, then a polite goodbye. None if neither applies."""
        words, step = self.config.answer_words, state.step
        absent = bool(words["no_company"].search(text))
        if step == "company":
            if absent or reading.intent == "yes":
                state.reason = "no_company"
                return self._end(state, "unqualified")
            if reading.intent != "no":
                return self.not_understood(state)
            state.step, state.unclear = state.resume or "lunch", 0
            return f"{self._say(self.config.phrases['noted'])} {self.ask(state, again=True)}"
        if absent:
            state.resume, state.follow_up = step, None
            return self._go(state, "company")
        people = self._people(text)
        if step == "size":
            if people is None and self._unsure_size(text):
                state.unclear = 0
                return self._go(state, "rough")
            if people is not None:
                state.people = people
            elif reading.intent == "yes" or (words["more"].search(text) and not _NEVER.search(text)):  # "nie mehr" is no more
                state.unclear = 0
                return self.ask(state, again=True)  # "yes, some days": how many then?
            elif not (reading.intent == "no" or words["fewer"].search(text)):
                return self.not_understood(state)
            state.unclear = 0
            if state.people >= self.minimum:
                return self._sized(state)
            state.reason = "size"
            return self._end(state, "unqualified")
        if step == "rough":
            # "Fewer than 50" names the number from the question: the word beside it is the answer, not the number.
            bound = people in (None, self.minimum, self.minimum - 1) and bool(words["fewer"].search(text) or words["more"].search(text))
            if people is not None and not bound:
                state.people, state.unclear = people, 0
                return self._sized(state)
            if words["fewer"].search(text):
                state.reason = "size"
                return self._end(state, "unqualified")
            if words["more"].search(text):
                state.large, state.unclear = True, 0
                return self._sized(state)
            if words["dont_know"].search(text):
                return self._go(state, "callback")  # no booking on a size nobody knows
            return self.not_understood(state)
        # A number of people said in passing, at any other step, is taken as said.
        corrected = (people is not None and 2 <= people < self.minimum and (state.people is not None or step in ("offer", "when", "confirm", "callback")) and _CORRECTED.search(text)
                     and not _NOT_PEOPLE.search(text) and self.words.read_day(text, self.today) is None and self.words.read_time(text) is None)
        if people is not None and step != "people" and (_PEOPLE_WORDS.search(text) or corrected):
            state.people = people
            if people < self.minimum:
                state.follow_up = None
                return self._go(state, "size")
        return None

    def _agrees(self, state: CallState, text: str, reading: Reading) -> bool:
        day, at = self.words.read_day(text, self.today), self.words.read_time(text)
        agreed = reading.intent == "yes" or (reading.intent != "question" and bool(self.config.answer_words["yes"].search(text)))
        if day and state.day and self.words.names_weekday_only(text) and day.weekday() == state.day.weekday():
            day = state.day  # "Tuesday" after "Tuesday the 12th" means that one
        return agreed and "?" not in text and not _NEVER.search(text) and day in (None, state.day) and at in (None, state.at)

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
        if day and state.day and state.at and self.words.names_weekday_only(text):  # a correction stays in the week that was agreed
            moved = state.day + timedelta(days=day.weekday() - state.day.weekday())
            day = moved if when.is_open(moved, None, self.config.booking, self.today) else day
        day, at = day or state.day, at or self._rough_time(state, text) or state.at
        state.step = "when"
        if (day and not when.is_open(day, at, self.config.booking, self.today)) or (at and not self._hour_open(at)):
            state.day = state.at = None
            return f"{self._say(self.config.phrases['bad_time'])} {self.ask(state, again=True)}"
        state.day, state.at = day, at
        return self._go(state, "confirm" if day and at else "when")

    def _rough_time(self, state: CallState, text: str) -> time | None:
        """After "what time on that day?", a bare hour or a part of the day. It is read back before anything is booked."""
        if not state.day or state.at:
            return None
        bare = re.fullmatch(r"\W*(\d{1,2})\W*", self.words.digits(text))
        if bare:
            hour = int(bare[1]) + (12 if int(bare[1]) <= 5 else 0)
            return time(hour) if hour < 24 else None
        return next((time(hour) for key, hour in (("morning", 10), ("afternoon", 14)) if self.config.answer_words[key].search(text)), None)

    def _hour_open(self, at: time) -> bool:
        return time(self.config.booking.first_hour) <= at <= time(self.config.booking.last_hour)

    def _go(self, state: CallState, step: str, *, again: bool = False) -> str:
        state.step = step
        return self.ask(state, again=again)

    def _end(self, state: CallState, result: str) -> str:
        state.result = result
        return self._say(self.config.close[result], appointment=self.appointment_words(state))
