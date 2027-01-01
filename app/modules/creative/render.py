"""Turns one copy into finished files: pictures, carousel cards with a PDF, or a video with its cover."""

from __future__ import annotations

import base64
import io
import re
import struct
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.modules.creative.config import Angle, CreativeConfig, Format, Output
from app.modules.creative.copy import Copy
from app.modules.creative.edge import Edge
from app.modules.creative.video import write_mp4

TEMPLATES = Path(__file__).resolve().parent / "templates"
FONTS = Path(__file__).resolve().parents[2] / "web/static/fonts"
_FONT_FILES = (
    ("DM Sans", 400, "normal", "dm-sans-latin-400-normal"), ("DM Sans", 500, "normal", "dm-sans-latin-500-normal"),
    ("Newsreader", 500, "normal", "newsreader-latin-500-normal"), ("Newsreader", 500, "italic", "newsreader-latin-500-italic"),
    ("Newsreader", 600, "normal", "newsreader-latin-600-normal"), ("Newsreader", 600, "italic", "newsreader-latin-600-italic"),
)
CARDS = 5

Progress = Callable[[int], None]
# Sets the time of every animation and returns how far each one is. The same answer means the same picture.
_SEEK = ("document.getAnimations().map(a => {{ a.pause(); a.currentTime = {ms}; "
         "return a.effect.getComputedTiming().progress; }}).join()")


@lru_cache(maxsize=1)
def _fonts() -> tuple[tuple[str, int, str, str], ...]:
    return tuple((family, weight, style, base64.b64encode((FONTS / f"{name}.woff2").read_bytes()).decode("ascii"))
                 for family, weight, style, name in _FONT_FILES)


@lru_cache(maxsize=1)
def _environment() -> Environment:
    # An amount and its currency never part at a line break.
    return Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True, undefined=StrictUndefined,
                       finalize=lambda value: value.replace(" €", "\u00a0€") if isinstance(value, str) else value)


def page_html(copy: Copy, angle: Angle, format_: Format, output: Output, config: CreativeConfig, first: str = "text") -> str:
    number = re.match(r"^((?:Über |Over |Rund |Around )?)(€?\d+(?:[.,]\d+)?)(?![\d:])[\s.,]*(.+)$", copy.headline)
    split = re.match(r"^(.+?[.?!])\s+(.+)$", copy.headline)
    return _environment().get_template(f"{format_.template}.html").render(
        copy=copy, art=angle.art, theme=angle.theme, first=first, fictional=angle.fictional, chat=angle.chat, story=angle.story, number=number.groups() if number else None,
        split=split.groups() if split else None, config=config, fonts=_fonts(),
        width=output.width, height=output.height, seconds=config.video_seconds,
    )


def render(copy: Copy, angle: Angle, format_: Format, config: CreativeConfig, folder: Path,
           progress: Progress = lambda percent: None, first: str = "text") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Writes the files into `folder` and returns them with one entry per check."""
    folder.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, Any]] = []
    overflow: set[str] = set()
    brands = True
    opened: tuple[int, int] | None = None
    page = folder / "page.html"
    try:
        with Edge() as edge:
            for number, output in enumerate(format_.outputs):
                if opened != (output.width, output.height):
                    page.write_text(page_html(copy, angle, format_, output, config, first), encoding="utf-8")
                    edge.open(page, output.width, output.height * (CARDS if output.kind in ("cards", "pdf") else 1))
                    overflow |= set(edge.evaluate("window.fitted"))
                    brands = brands and bool(edge.evaluate("[...document.querySelectorAll('.sheet')].every(s => s.querySelector('[data-brand]'))"))
                    opened = (output.width, output.height)
                for name, data in _files(edge, output, config, folder, progress, format_.cover_at):
                    if data is not None:
                        (folder / name).write_bytes(data)
                    files.append(_describe(folder / name, output))
                progress(round(100 * (number + 1) / len(format_.outputs)))
    finally:
        page.unlink(missing_ok=True)
    checks = [
        {"name": "Text fits", "ok": not overflow, "detail": f"Too long: {', '.join(sorted(overflow))}" if overflow else "Every text is completely visible"},
        {"name": "Brand", "ok": brands, "detail": "The Bella&Bona name is on every card" if brands else "The Bella&Bona name is missing"},
    ]
    return files, checks + [check for output in format_.outputs for check in _check(output, files, config)]


def _files(edge: Edge, output: Output, config: CreativeConfig, folder: Path, progress: Progress, cover_at: float) -> Iterator[tuple[str, bytes | None]]:
    """File names with their content, or None for a file that is already written."""
    if output.kind == "image":
        yield f"{output.name}_{output.width}x{output.height}.png", edge.screenshot()
    elif output.kind == "cards":
        for card in range(CARDS):
            yield (f"{output.name}_{card + 1}_{output.width}x{output.height}.png",
                   edge.screenshot(clip=(0, card * output.height, output.width, output.height)))
    elif output.kind == "pdf":
        yield f"{output.name}.pdf", edge.pdf()
    elif output.kind == "cover":
        edge.evaluate(_SEEK.format(ms=config.video_seconds * cover_at * 1000))
        yield f"{output.name}_{output.width}x{output.height}.jpg", edge.screenshot("jpeg")
    else:
        total = round(config.video_seconds * config.fps)

        def frames() -> Iterator[bytes]:
            shown, picture = None, b""
            for number in range(total):
                state = edge.evaluate(_SEEK.format(ms=number * 1000 / config.fps))
                if state != shown:
                    shown, picture = state, edge.screenshot("jpeg")
                if number % config.fps == 0:
                    progress(round(95 * number / total))
                yield picture

        name = f"{output.name}_{output.width}x{output.height}.mp4"
        write_mp4(folder / name, frames(), output.width, output.height, config.fps)
        yield name, None


# ---------------------------------------------------------------------- checks
def _describe(path: Path, output: Output) -> dict[str, Any]:
    """Measured from the finished file, never taken over from the configuration."""
    entry: dict[str, Any] = {"name": path.name, "kind": output.kind, "output": output.name, "networks": output.networks,
                             "bytes": path.stat().st_size}
    if output.kind == "pdf":
        from pypdf import PdfReader

        pages = PdfReader(io.BytesIO(path.read_bytes())).pages
        box = pages[0].mediabox
        # A PDF is measured in points: 72 to the inch, where the browser counts 96 pixels.
        return entry | {"pages": len(pages), "width": round(float(box.width) * 96 / 72), "height": round(float(box.height) * 96 / 72)}
    if path.suffix == ".png":
        width, height = struct.unpack(">II", path.read_bytes()[16:24])
        return entry | {"width": width, "height": height}
    import av

    with av.open(str(path)) as media:
        stream = media.streams.video[0]
        entry |= {"width": stream.width, "height": stream.height}
        if output.kind == "video":
            entry |= {"codec": stream.codec_context.name, "fps": float(stream.average_rate or 0),
                      "seconds": round((media.duration or 0) / av.time_base, 2)}
    return entry


def _check(output: Output, files: list[dict[str, Any]], config: CreativeConfig) -> list[dict[str, Any]]:
    own = [f for f in files if f["output"] == output.name]
    wanted = CARDS if output.kind == "cards" else 1
    # The browser rounds a PDF page to whole points, which can be one pixel.
    slack = 1 if output.kind == "pdf" else 0
    sizes = len(own) == wanted and all(
        abs(f["width"] - output.width) <= slack and abs(f["height"] - output.height) <= slack for f in own)
    weights = all(output.min_kb * 1024 <= f["bytes"] <= output.max_mb * 1024 * 1024 for f in own)
    label = f"{output.name.capitalize()}: "
    checks = [
        {"name": label + "size", "ok": sizes, "detail": f"{wanted} x {output.width} x {output.height} pixels for {' and '.join(output.networks)}"},
        {"name": label + "file weight", "ok": weights, "detail": f"{max((f['bytes'] for f in own), default=0) / 1024 / 1024:.1f} MB, at most {output.max_mb:g} MB"},
    ]
    if output.kind == "pdf":
        checks.append({"name": label + "pages", "ok": bool(own) and own[0]["pages"] == CARDS, "detail": f"{CARDS} pages"})
    if output.kind == "video":
        ok = bool(own) and own[0]["codec"] == "h264" and own[0]["fps"] == config.fps and abs(own[0]["seconds"] - config.video_seconds) < 0.1
        checks.append({"name": label + "encoding", "ok": ok, "detail": f"H.264, {config.fps} frames per second, {config.video_seconds:g} seconds"})
    return checks
