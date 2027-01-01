"""Holds a simulated call and stores every turn. Nothing here can dial a number, and every call is stored as simulated."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.ai.base import AIProvider
from app.ai.errors import AIError
from app.ai.registry import create_provider
from app.core.config_loader import config_for_settings
from app.core.errors import ConflictError, GrowthOSError, NotFoundError
from app.db.base import utc_now
from app.db.models import CrmActivity, VoiceCallOutcome, VoiceCallSession, VoiceSessionStatus
from app.modules.companies.service import get_company
from app.modules.crm.clock import to_berlin
from app.modules.outreach.config import load_outreach_configs
from app.modules.outreach.facts import CONTACT, company_facts
from app.modules.voice import aftercall
from app.modules.voice.aftercall import HUNG_UP
from app.modules.voice.answers import ask_label, ask_model, label_request
from app.modules.voice.config import DEFAULT, VoiceConfig, load_voice_config, offer_words
from app.modules.voice.dialogue import BEFORE_THE_CALL, CallState, Dialogue, Reading, read_by_rules
from app.modules.voice.speech import Speech
from app.research.service import ResearchService
from app.settings import Settings

log = logging.getLogger(__name__)
OUTCOMES = {
    "booked": VoiceCallOutcome.INTERESTED, "callback": VoiceCallOutcome.CALLBACK_REQUESTED, "refused": VoiceCallOutcome.NOT_INTERESTED,
    "no_consent": VoiceCallOutcome.PENDING, "voicemail": VoiceCallOutcome.PENDING, "unqualified": VoiceCallOutcome.PENDING, "unclear": VoiceCallOutcome.FAILED,
}
RESULT = "result"  # the last entry of a transcript: what the steps of the call recorded, not what a model concluded


@dataclass
class _Call:
    id: int
    company_id: int
    dialogue: Dialogue
    config: VoiceConfig
    offer_facts: list[str]
    company_facts: list[str]
    state: CallState = field(default_factory=CallState)
    turns: list[dict[str, Any]] = field(default_factory=list)
    audio: dict[int, bytes] = field(default_factory=dict)
    heard: dict[int, bytes] = field(default_factory=dict)  # what the microphone recorded with consent, by turn
    crm: dict[str, Any] | None = None
    finished: threading.Event = field(default_factory=threading.Event)  # recording and summary are done
    lock: threading.Lock = field(default_factory=threading.Lock)
    touched: float = field(default_factory=time.monotonic)  # last thing said


class VoiceService:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings, research: ResearchService) -> None:
        self._sessions, self._settings, self._research = sessions, settings, research
        self.speech = Speech(settings)
        self._call: _Call | None = None  # one call at a time: there is one microphone and one model
        self._starting = threading.Lock()
        self._asking: threading.Thread | None = None  # a question to the model that is still open
        self._loading = threading.Lock()

    def in_call(self) -> bool:
        """Whether somebody is on the line. A call nobody speaks in for three minutes was left open."""
        call = self._call
        return call is not None and not call.finished.is_set() and time.monotonic() - call.touched < 180

    def recover(self) -> None:
        """A call cannot continue after a restart."""
        with self._sessions() as session:
            session.execute(update(VoiceCallSession).where(VoiceCallSession.status == VoiceSessionStatus.IN_PROGRESS)
                            .values(status=VoiceSessionStatus.CANCELLED, ended_at=utc_now()))
            session.commit()

    # --------------------------------------------------------------- the model
    def _model(self, seconds: float | None = None) -> Callable[[], AIProvider] | None:
        """A way to reach the local model with a time limit, or None while it cannot be used."""
        config = load_voice_config(self._settings)
        return self._research.spare_model(seconds or config.ai.background_seconds, 0) if config.ai.enabled else None

    def _prepare(self, language: str) -> None:
        """Loads the models while the greeting plays, so that the first answer is not the slowest one."""
        try:
            if self.speech.missing(language) is None:
                self.speech.load(language)
            self._load_model(load_voice_config(self._settings, language))
        except (GrowthOSError, OSError) as exc:
            log.warning("Voice models were not loaded in advance: %s", exc)

    def _load_model(self, config: VoiceConfig) -> None:
        if not self._loading.acquire(blocking=False):
            return  # being loaded already
        try:
            if make := self._model():
                provider = make()
                try:
                    provider.generate(label_request("Guten Tag", config, "voice-load"))
                finally:
                    provider.close()
        except GrowthOSError as exc:
            log.warning("The local model was not loaded in advance: %s", exc)
        finally:
            self._loading.release()

    def _understand(self, call: _Call, text: str) -> Reading:
        """The rules, and for what they cannot read the local model, if it answers within the time limit."""
        reading = read_by_rules(text, call.config)
        ai = call.config.ai
        if not ai.in_call or not call.dialogue.needs_model(call.state, text, reading):
            return reading
        if self._asking and self._asking.is_alive():
            return reading  # the model has not finished the last one: nobody waits for it twice
        question = call.dialogue.ask(call.state, again=True)
        got: list[Reading] = []

        def work() -> None:
            try:
                got.append(self._ask_in_call(call, text, reading, question))
            except (GrowthOSError, OSError) as exc:
                log.warning("The local model did not help in the call: %s", exc)

        # A thread, because the limit covers everything: finding the runtime, connecting and the answer.
        self._asking = threading.Thread(target=work, name="voice-model", daemon=True)
        self._asking.start()
        self._asking.join(ai.timeout_seconds)
        return got[0] if got else reading

    def _ask_in_call(self, call: _Call, text: str, reading: Reading, question: str) -> Reading:
        if (make := self._model(call.config.ai.timeout_seconds)) is None:
            return reading
        provider = make()
        try:
            if provider.health().loaded_bytes is None:  # loading takes longer than anybody waits
                threading.Thread(target=self._load_model, args=(call.config,), name="voice-load", daemon=True).start()
                return reading
            if reading.intent != "question":
                got = ask_label(text, provider, call.config)
            else:
                named = [f"{key}: {words}" for key, words in zip(call.config.answers, call.offer_facts)]
                facts = [*named, *(f"{call.config.ai.about_company}: {f}" for f in call.company_facts)]
                got = ask_model(text, question, facts, provider, call.config, allowed=call.offer_facts)
        finally:
            provider.close()
        # A question stays one even if the model did not help: the agent then passes it on to a colleague.
        return reading if got.intent == "unclear" else got

    # ---------------------------------------------------------------- the call
    def start(self, company_id: int, language: str = DEFAULT, *, record: bool = False) -> dict[str, Any]:
        """`record` is the consent given before the call. Without it no sound is kept at all."""
        config = load_voice_config(self._settings, language)
        offer = offer_words(config_for_settings(self._settings).offer, language)
        with self._starting, self._sessions() as session:
            company = get_company(session, company_id)
            outreach = next(iter(load_outreach_configs(self._settings).values()))
            facts = [f"{f.label}: {f.words or f.quotation}" for f in company_facts(session, company, outreach) if f.kind != CONTACT]
            row = VoiceCallSession(
                company_id=company.id, campaign_id=company.campaign_id, status=VoiceSessionStatus.IN_PROGRESS,
                is_simulated=True, started_at=utc_now(), language=config.language, transcript=[])
            session.add(row)
            session.commit()
            dialogue = Dialogue(config, offer, to_berlin(utc_now()).date(), company.campaign.min_employees)
            call = _Call(row.id, company.id, dialogue, config, [dialogue.answer(k) for k in config.answers], facts)
            call.state.recording = record
            previous, self._call = self._call, call
        if previous:
            with previous.lock:
                self._hang_up(previous)
        threading.Thread(target=self._prepare, args=(language,), name="voice-load", daemon=True).start()
        with call.lock:
            self._add(call, "agent", dialogue.ask(call.state))
            self._store(call)
            return self._view(call, 0)

    def turn(self, call_id: int, *, text: str = "", audio: bytes | None = None) -> dict[str, Any]:
        call = self._active(call_id)
        with call.lock:
            if call.state.result:
                raise ConflictError("This call has ended")
            raw = self.speech.listen(audio, call.config.language) if audio is not None else text
            sure = getattr(raw, "sure", True)
            heard = " ".join(raw.replace("’", "'").split())[:1000]
            first = len(call.turns)
            if not heard:
                return self._view(call, first) | {"silent": True}
            reading = self._understand(call, heard) if sure else Reading()
            number = len(call.turns) + 1
            self._add(call, "prospect", heard, input="typed" if audio is None else "voice", understood=reading.intent, by=reading.by)
            # Words the recognition is not sure of are asked again: nothing is taken from them.
            self._add(call, "agent", call.dialogue.reply(call.state, heard, reading) if sure else call.dialogue.not_understood(call.state))
            if not call.state.recording:
                call.heard.clear()
            elif audio is not None:
                call.heard[number] = audio
            self._store(call)
            return self._view(call, first)

    def end(self, call_id: int) -> dict[str, Any]:
        """The prospect hung up. Ending a call twice changes nothing."""
        call = self._active(call_id)
        with call.lock:
            self._hang_up(call)
            return self._view(call, len(call.turns))

    def status(self, call_id: int) -> dict[str, Any]:
        """Whether recording and summary of a call are ready."""
        with self._sessions() as session:
            row = self._row(session, call_id)
            finished = self._call.finished.is_set() if self._call and self._call.id == call_id else True
            return {"id": row.id, "finished": finished, "summary": row.summary, "recording": self._file(row) is not None}

    def recording(self, call_id: int) -> Path:
        with self._sessions() as session:
            if (path := self._file(self._row(session, call_id))) is None:
                raise NotFoundError("There is no recording of this call")
            return path

    def _file(self, row: VoiceCallSession) -> Path | None:
        folder = self._settings.resolved_recordings_dir
        path = folder / Path(row.recording_path).name if row.recording_path else None  # only the name counts, never a path from the database
        return path if path and path.is_file() else None

    def audio(self, call_id: int, number: int) -> bytes:
        call = self._active(call_id)
        turn = next((t for t in call.turns if t["n"] == number and t["who"] == "agent"), None)
        if turn is None:
            raise NotFoundError("There is no such sentence in this call")
        return self.audio_of(call, turn)

    def audio_of(self, call: _Call, turn: dict[str, Any]) -> bytes:
        if turn["n"] not in call.audio:
            call.audio[turn["n"]] = self.speech.say(turn["text"], call.config.language)
        return call.audio[turn["n"]]

    def recent(self, campaign_id: int | None, limit: int = 10) -> Sequence[VoiceCallSession]:
        with self._sessions() as session:
            return session.scalars(
                select(VoiceCallSession).where(VoiceCallSession.campaign_id == campaign_id)
                .options(joinedload(VoiceCallSession.company)).order_by(VoiceCallSession.id.desc()).limit(limit)).all()

    # ---------------------------------------------------------- after the call
    def _finish(self, call: _Call) -> None:
        """Recording and summary take a few seconds, so they do not delay the goodbye. The CRM entry exists already."""
        try:
            self._record(call)
        except Exception:  # a call without a recording is still a call
            log.exception("The recording of call %d could not be written", call.id)
        try:
            self._summarise(call)
        except Exception:
            log.exception("The summary of call %d keeps the template", call.id)
        finally:
            call.heard.clear()
            call.finished.set()

    def _record(self, call: _Call) -> None:
        if not call.state.recording or call.state.result in ("no_consent", "voicemail") or self.speech.missing(call.config.language):
            return  # nobody agreed to a recording
        clips = []
        for turn in call.turns:
            if turn["who"] == "agent":
                clips.append(self.audio_of(call, turn))
            elif turn["n"] in call.heard:
                clips.append(call.heard[turn["n"]])
        with self._sessions() as session:
            row = self._row(session, call.id)
            name = f"voice-{call.id}-{row.started_at or utc_now():%Y%m%d-%H%M%S}.wav"
            aftercall.save_recording(clips, self._settings.resolved_recordings_dir / name)
            row.recording_path = name
            session.commit()

    def _summarise(self, call: _Call) -> None:
        if call.state.result in ("no_consent", "voicemail") or (make := self._model()) is None:
            return
        provider = make()
        try:
            text = aftercall.summary(call.turns, self.result(call.state), provider)
        finally:
            provider.close()
        with self._sessions() as session:
            self._row(session, call.id).summary = text
            if entry := session.scalar(select(CrmActivity).where(CrmActivity.external_id == f"voice:{call.id}", CrmActivity.is_simulated.is_(True))):
                entry.description = text
            session.commit()

    def _write_crm(self, session: Session, call: _Call, note: str) -> dict[str, Any] | None:
        """In the same transaction as the end of the call. If the CRM refuses, the call itself is still stored."""
        if call.state.result == HUNG_UP and call.state.step in BEFORE_THE_CALL:
            return None  # nothing was said yet
        try:
            with session.begin_nested():
                entry = aftercall.write_crm(session, call.id, call.company_id, self.result(call.state), note)
        except GrowthOSError as exc:
            log.error("Call %d has no CRM entry: %s", call.id, exc)
            return {"error": exc.message}
        return {"company_id": call.company_id, "status": entry.crm_status, "next_step": entry.next_step, "due": entry.next_step_due_at.isoformat() if entry.next_step_due_at else None,
                "kept": entry.activity_type == aftercall.KEPT_ACTIVITY}

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _row(session: Session, call_id: int) -> VoiceCallSession:
        if (row := session.get(VoiceCallSession, call_id)) is None:
            raise NotFoundError("There is no such call")
        return row

    def _active(self, call_id: int) -> _Call:
        if self._call is None or self._call.id != call_id:
            raise NotFoundError("This call is not active any more. Start a new one")
        return self._call

    def _hang_up(self, call: _Call) -> None:
        if not call.state.result:
            call.state.result = HUNG_UP
            self._store(call)

    @staticmethod
    def _add(call: _Call, who: str, text: str, **more: str) -> None:
        call.touched = time.monotonic()
        call.turns.append({"n": len(call.turns) + 1, "who": who, "text": text, "at": utc_now().isoformat(), **more})

    @staticmethod
    def result(state: CallState) -> dict[str, Any]:
        at = state.appointment if state.result == "booked" else None
        return {"who": RESULT, "result": state.result, "appointment_type": (state.kind or "tasting") if at else None,
                "appointment_at": at.isoformat() if at else None, "people": state.people, "reason": state.reason, "objections": list(state.objections), "recording": state.recording}

    def _store(self, call: _Call) -> None:
        ended = call.state.result
        with self._sessions() as session:
            row = session.get(VoiceCallSession, call.id)
            if row is None:
                raise NotFoundError("This call was deleted")
            row.transcript = [*call.turns, *([self.result(call.state)] if ended else [])]
            if ended:
                row.ended_at = utc_now()
                row.duration_seconds = max(0, round((row.ended_at - row.started_at).total_seconds())) if row.started_at else None
                row.status = VoiceSessionStatus.CANCELLED if ended == HUNG_UP else VoiceSessionStatus.COMPLETED
                row.outcome = OUTCOMES.get(ended, VoiceCallOutcome.PENDING)
                row.summary = aftercall.template_summary(self.result(call.state))
                call.crm = self._write_crm(session, call, row.summary)
            session.commit()
        if ended:
            threading.Thread(target=self._finish, args=(call,), name="voice-finish", daemon=True).start()

    def _view(self, call: _Call, first: int) -> dict[str, Any]:
        ended = call.state.result is not None
        return {"id": call.id, "is_simulated": True, "step": call.state.step, "ended": ended, "recording": call.state.recording,
                "turns": [{k: t[k] for k in ("n", "who", "text")} for t in call.turns[first:]],
                "result": self.result(call.state) if ended else None, "crm": call.crm}
