"""German and English speech on this computer: faster-whisper listens, Piper speaks. Both read their models from a folder and never go online."""

from __future__ import annotations

import io
import logging
import os
import re
import threading
import wave
from importlib.util import find_spec
from typing import Any

from app.core.errors import GrowthOSError, InvalidRequestError
from app.settings import Settings

log = logging.getLogger(__name__)
LISTENER = "whisper-small"
VOICES = {"de": "piper/de_DE-thorsten-medium.onnx", "en": "piper/en_GB-cori-medium.onnx"}
MAX_SECONDS = 60
UNSURE_LOGPROB = -1.0  # below this the words are a guess
FOREIGN_BELOW = 0.15  # the chance of the call's language, below which the speech was in another one
CHECK_LANGUAGE_FROM = 4  # words; shorter phrases are too little to tell one language from another
# Words of this call, so that short answers are heard as what they are.
HINTS = {"de": "Ja Genau Nein Stimmt Passt Kantine Verkostung Online-Demo Bella und Bona", "en": "Yes Correct No Canteen Tasting Online demo Bella and Bona"}
# How the name is spoken. The English voice needs the sounds, otherwise "Bona" is heard as another word;
# the space belongs to them, or the name runs into the next word.
NAME = {"de": "Bella und Bona", "en": "Bella and [[bˈɒnɑː ]]"}
PACE = {"de": 1.0, "en": 1.15}  # the English voice ran at about 190 words a minute, too fast for a call
_MONTH = "Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember"
_DATE = re.compile(rf"\bden (\d{{1,2}})\. (?={_MONTH})")
_UNITS = ("", "ein", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun")
_FIRST = ("", "ers", "zwei", "drit", "vier", "fünf", "sechs", "sieb", "ach", "neun", "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn")


def _ordinal(day: int) -> str:
    if day < 20:
        return _FIRST[day] + "ten"
    unit, ten = day % 10, ("zwanzig", "dreißig")[day // 10 - 2]
    return (f"{_UNITS[unit]}und" if unit else "") + ten + "sten"


def to_say(text: str, language: str) -> str:
    """The text as the voices should get it: the name as it sounds, and German dates in words.

    "den 5. Januar" is read by the voice as "den fünf.", a pause, "Januar".
    """
    if language == "de":
        text = _DATE.sub(lambda m: f"den {_ordinal(int(m[1]))} ", text)
        return re.sub(r"Bella\s*(?:&|und|and)\s*Bona", NAME[language], text)
    text = re.sub(r"Bella\s*(?:&|and)\s*Bona[’']s", "Bella and [[bˈɒnɑːz ]]", text)
    return re.sub(r"Bella\s*(?:&|und|and)\s*Bona", NAME[language], text)


class Heard(str):
    """What was said, and whether the recognition is sure enough to act on it."""

    sure: bool = True

    def __new__(cls, text: str, sure: bool = True) -> Heard:
        heard = super().__new__(cls, text)
        heard.sure = sure
        return heard


class SpeechUnavailable(GrowthOSError):
    code = "speech_unavailable"
    http_status = 503


class Speech:
    """Models are loaded with the first call. One request at a time: both parts use most of the processor."""

    def __init__(self, settings: Settings) -> None:
        self._folder = settings.resolved_speech_dir
        self._listening, self._speaking = threading.Lock(), threading.Lock()
        self._listener: Any = None
        self._voices: dict[str, Any] = {}

    def missing(self, language: str = "de") -> str | None:
        """Why speech cannot be used, or None. Loads nothing."""
        if find_spec("faster_whisper") is None or find_spec("piper_tts") is None:
            return "The speech packages are not installed. Run: pip install -r requirements.txt"
        if not (self._folder / LISTENER / "model.bin").is_file() or not (self._folder / VOICES[language]).is_file():
            return "The speech models are not downloaded. Run: python scripts/speech_setup.py"
        return None

    def load(self, language: str = "de") -> None:
        if reason := self.missing(language):
            raise SpeechUnavailable(reason)
        self._load_voice(language)
        self._load_listener()

    def _load_voice(self, language: str) -> None:
        with self._speaking:
            if language not in self._voices:
                from piper_tts import PiperVoice

                self._voices[language] = PiperVoice.load(str(self._folder / VOICES[language]))

    def _load_listener(self) -> None:
        with self._listening:
            if self._listener is None:
                from faster_whisper import WhisperModel

                self._listener = WhisperModel(
                    str(self._folder / LISTENER), device="cpu", compute_type="int8", cpu_threads=min(12, os.cpu_count() or 4), local_files_only=True)

    def say(self, text: str, language: str = "de") -> bytes:
        """A WAV file. Speaking never waits for the recognition model."""
        if reason := self.missing(language):
            raise SpeechUnavailable(reason)
        self._load_voice(language)
        buffer = io.BytesIO()
        with self._speaking, wave.open(buffer, "wb") as file:
            voice = self._voices[language]
            from piper_tts import SynthesisConfig

            voice.synthesize_wav(to_say(text, language), file, syn_config=SynthesisConfig(length_scale=voice.config.length_scale * PACE[language]))
        return buffer.getvalue()

    def listen(self, audio: bytes, language: str = "de") -> Heard:
        """The words in a recording of the browser. Empty if nobody spoke."""
        self.load(language)
        with self._listening:
            try:
                segments, info = self._listener.transcribe(
                    io.BytesIO(audio), language=language, beam_size=1, vad_filter=True, condition_on_previous_text=False, hotwords=HINTS[language],
                    without_timestamps=True)
                if info.duration > MAX_SECONDS:
                    raise InvalidRequestError(f"One answer may take {MAX_SECONDS} seconds at most")
                kept = [s for s in segments if s.no_speech_prob < 0.8]
                text = " ".join(s.text.strip() for s in kept).strip()
                if not text:
                    return Heard("")
                sure = sum(s.avg_logprob for s in kept) / len(kept) >= UNSURE_LOGPROB
                # "Ja genau" said by a German speaker has been scored as 6 percent German.
                if sure and info.duration >= 1.5 and len(text.split()) >= CHECK_LANGUAGE_FROM:
                    sure = self._in_language(audio, language)
                return Heard(text, sure)
            except GrowthOSError:
                raise
            except Exception as exc:  # the decoder has many error types, all of them mean an unreadable file
                log.warning("Unreadable recording: %s", type(exc).__name__)
                raise InvalidRequestError("This recording cannot be read") from exc

    def _in_language(self, audio: bytes, language: str) -> bool:
        """Speech in another language comes out as nonsense in this one, so it is checked before the words are used."""
        from faster_whisper.audio import decode_audio

        found, _, chances = self._listener.detect_language(decode_audio(io.BytesIO(audio), sampling_rate=16_000))
        return found == language or dict(chances).get(language, 0.0) >= FOREIGN_BELOW
