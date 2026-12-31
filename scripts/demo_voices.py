"""Files the public demo serves so that the visitor's browser can speak with the neural voices of this project.

    python scripts/demo_voices.py [folder]

Speech in both directions runs in the browser. Two Piper voices (German "Thorsten": CC0; English "Cori": public-domain LibriVox recordings, dataset CC BY 4.0) and the
browser runtime onnxruntime-web (MIT). Versions are fixed and every file is checked against its SHA-256 sum. Runs when
the demo image is built, and once on a computer that tries the demo locally.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import sys
import tarfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
_VOICES = "https://huggingface.co/rhasspy/piper-voices/resolve/b35e8d70c72a6e090b48d2886a80bce91d8a9593"
_DE = f"{_VOICES}/de/de_DE/thorsten/medium/de_DE-thorsten-medium.onnx"
_EN = f"{_VOICES}/en/en_GB/cori/medium/en_GB-cori-medium.onnx"
FILES = {
    "de.onnx": (_DE, "fd270eb3d1ebf91d763f8a0f949b1b1bebdfefaea18c3aaf8577dd34536e064f"),
    "de.onnx.json": (f"{_DE}.json", "e5bb7410dcbbcc0be6f4544f6bc66612b315ab5cb3099ec44bb46d860bc7cca9"),
    "en.onnx": (_EN, "2e0a55e140de672aa19b182602b407607bd2e6c35fc6020c0b1516053c02e995"),
    "en.onnx.json": (f"{_EN}.json", "7204f5ead17759278419129290e51ebb414f09f7ac6cd0e567532592956bbbac"),
}
# Voices this computer already has, under the names of scripts/speech_setup.py.
LOCAL = {name: ROOT / "data" / "speech" / "piper" / url.rsplit("/", 1)[1] for name, (url, _) in FILES.items()}
RUNTIME = ("https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-1.31.1.tgz",
           "bdccdb9fbb9ab537247c0c734e9b1d2b1b338b4f2a09faa58f0dc1cfa27c312c")
RUNTIME_FILES = ("ort.wasm.min.js", "ort.wasm.min.mjs", "ort-wasm-simd-threaded.mjs", "ort-wasm-simd-threaded.wasm")
# Speech recognition in the browser: Whisper base (OpenAI, MIT), converted for onnxruntime-web, and transformers.js (Apache 2.0).
_WHISPER = "https://huggingface.co/onnx-community/whisper-base/resolve/27a07b4b52b3a4c5886134bb4320e93e1a4bbc7c"
WHISPER_FILES = {
    "config.json": "f4d0608f7d918166da7edb3e188de5ef1bfe70d9802e785d271fd88111e9cf4b",
    "generation_config.json": "61070cf8de25b1e9256e8e102ded49d8d24a8369ed36ef84fdf21549e68125a0",
    "preprocessor_config.json": "a6a76d28c93edb273669eb9e0b0636a2bddbb1272c3261e47b7ca6dfdbac1b8d",
    "tokenizer.json": "27fc476bfe7f17299480be2273fc0608e4d5a99aba2ab5dec5374b4482d1a566",
    "tokenizer_config.json": "2e036e4dbacfdeb7242c7d4ec4149f4a16e86026048f94d1637e3a8ee9c6a573",
    "onnx/encoder_model_quantized.onnx": "5862993336bf33acd23736071aae2b32261d3b1b2f37780194460d4ef974dd46",
    "onnx/decoder_model_merged_quantized.onnx": "fa3ef9902734ce5ae6f9ef2bdb2ba9a6c4b5785b09f4f420ce036573dc9d090b",
}
LIBRARY = ("https://registry.npmjs.org/@huggingface/transformers/-/transformers-4.4.0.tgz",
           "e5c55d4f27080811827a54b159fbd3b31666c4fc67cd008ea7d3bf446e6cca45")


def _sum(path: Path) -> str:
    seen = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1 << 20):
            seen.update(block)
    return seen.hexdigest()


def _download(url: str, expected: str, target: Path) -> None:
    part = target.with_name(target.name + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=120) as response, part.open("wb") as file:
        response.raise_for_status()
        for block in response.iter_bytes(1 << 20):
            file.write(block)
    if _sum(part) != expected:
        part.unlink()
        raise SystemExit(f"{target.name} is not the expected file. Nothing was kept.")
    part.replace(target)


def main() -> int:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "demo-voices"
    folder.mkdir(parents=True, exist_ok=True)
    for name, (url, expected) in FILES.items():
        target = folder / name
        if target.is_file() and _sum(target) == expected:
            continue
        if LOCAL[name].is_file() and _sum(LOCAL[name]) == expected:
            shutil.copyfile(LOCAL[name], target)
        else:
            print(f"downloading {name}")
            _download(url, expected, target)
    if not all((folder / name).is_file() for name in RUNTIME_FILES):
        print("downloading the browser runtime")
        archive = folder / "runtime.tgz"
        _download(*RUNTIME, archive)
        with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as packed:
            for name in RUNTIME_FILES:  # only these three, written under these names
                (folder / name).write_bytes(packed.extractfile(f"package/dist/{name}").read())
        archive.unlink()
    for name, expected in WHISPER_FILES.items():
        target = folder / "stt" / "whisper-base" / name
        if not (target.is_file() and _sum(target) == expected):
            print(f"downloading whisper-base {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            _download(f"{_WHISPER}/{name}", expected, target)
    if not (folder / "transformers.web.min.js").is_file():
        archive = folder / "library.tgz"
        _download(*LIBRARY, archive)
        with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as packed:
            code = packed.extractfile("package/dist/transformers.web.min.js").read()
        # A worker cannot resolve a package name, so the runtime is named by its file on this site.
        named = code.replace(b'"onnxruntime-web/webgpu"', b'"./ort.wasm.min.mjs"')
        if named == code:
            raise SystemExit("The library does not import the runtime as expected. Nothing was written.")
        (folder / "transformers.web.min.js").write_bytes(named)
        archive.unlink()
    print(f"The demo voices are ready in {folder}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
