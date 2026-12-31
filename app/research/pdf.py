"""Text of a PDF by page. The file is untrusted, so it is parsed in a separate process that is stopped when it takes too long."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from app.research.config import Limits
from app.research.sources.base import BROKEN, ENCRYPTED, OK, SCANNED, TOO_LARGE

_WORKER = Path(__file__).with_name("pdf_worker.py")
MIN_CHARS_PER_PAGE = 50  # fewer on average means pictures of text


@dataclass(frozen=True)
class PdfText:
    status: str
    pages: tuple[str, ...] = ()  # page 1 is pages[0]; an empty page keeps its place
    reason: str | None = None
    title: str = ""
    created_on: str | None = None
    truncated: bool = False


def is_pdf(content: bytes) -> bool:
    return b"%PDF-" in content[:1024]


def read_pdf(content: bytes, limits: Limits) -> PdfText:
    if len(content) > limits.pdf_bytes:
        return PdfText(TOO_LARGE, reason=f"larger than {limits.pdf_bytes / 1_000_000:g} MB")
    if not is_pdf(content):
        return PdfText(BROKEN, reason="not a PDF file")
    try:
        # -I: neither the working folder nor environment variables decide what the worker imports.
        done = subprocess.run(
            [sys.executable, "-I", str(_WORKER), str(limits.pdf_pages), str(limits.pdf_chars)],
            input=content, capture_output=True, timeout=limits.pdf_seconds, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        answer = json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        return PdfText(BROKEN, reason=f"not readable within {limits.pdf_seconds:g} seconds")
    except (OSError, ValueError):
        return PdfText(BROKEN, reason="the reader stopped")
    if answer["status"] == "encrypted":
        return PdfText(ENCRYPTED, reason="protected with a password or restrictions")
    if answer["status"] != "ok" or not answer["pages"]:
        return PdfText(BROKEN, reason=f"damaged file ({answer.get('error') or 'no readable page'})")
    pages = tuple(answer["pages"])
    title, created = answer["title"] or "", answer["created"]
    if sum(len(p.strip()) for p in pages) < MIN_CHARS_PER_PAGE * len(pages):
        return PdfText(SCANNED, reason="almost no text, probably scanned; there is no text recognition", title=title, created_on=created)
    notes = []
    cut = len(pages) < answer["total_pages"] or sum(map(len, pages)) >= limits.pdf_chars
    if cut:
        notes.append(f"read up to page {len(pages)} of {answer['total_pages']}")
    if answer["failed_pages"]:
        notes.append(f"{answer['failed_pages']} pages unreadable")
    return PdfText(OK, pages, "; ".join(notes) or None, title, created, truncated=cut)
