"""The neural voices of the public demo. The server only turns a sentence into sound codes; the visitor's browser makes the audio.

So the free host does no heavy work, and the page gets the agent's audio itself, which the browser's own speech output
does not give: it can be written into the same recording as the visitor's voice.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.errors import NotFoundError
from app.modules.voice.speech import NAME
from app.settings import PROJECT_ROOT

FOLDER = Path(os.getenv("DEMO_VOICES", str(PROJECT_ROOT / "data" / "demo-voices")))
FILES = {  # everything the browser may download, with its type
    "de.onnx": "application/octet-stream", "en.onnx": "application/octet-stream", "ort.wasm.min.js": "text/javascript",
    "ort-wasm-simd-threaded.mjs": "text/javascript", "ort-wasm-simd-threaded.wasm": "application/wasm",
    # recognising the visitor's answers, also in the browser
    "ort.wasm.min.mjs": "text/javascript", "transformers.web.min.js": "text/javascript",
    **{f"stt/whisper-base/{name}": "application/json" for name in ("config.json", "generation_config.json", "preprocessor_config.json", "tokenizer.json", "tokenizer_config.json")},
    **{f"stt/whisper-base/onnx/{name}": "application/octet-stream" for name in ("encoder_model_quantized.onnx", "decoder_model_merged_quantized.onnx")},
}


@lru_cache(maxsize=2)
def _voice(language: str) -> Any:
    """The settings of a voice without its model: enough to turn text into codes."""
    path = FOLDER / f"{language}.onnx.json"
    if not path.is_file():
        raise NotFoundError("The natural voices are not installed")
    from piper_tts import PiperVoice
    from piper_tts.config import PiperConfig

    return PiperVoice(session=None, config=PiperConfig.from_dict(json.loads(path.read_text(encoding="utf-8"))))


def sounds(text: str, language: str) -> dict[str, Any]:
    voice = _voice(language)
    spoken = re.sub(r"Bella\s*(?:&|und|and)\s*Bona", NAME[language], text)
    settings = voice.config
    return {"sentences": [voice.phonemes_to_ids(phonemes) for phonemes in voice.phonemize(spoken) if phonemes],
            "rate": settings.sample_rate, "scales": [settings.noise_scale, settings.length_scale, settings.noise_w_scale]}
