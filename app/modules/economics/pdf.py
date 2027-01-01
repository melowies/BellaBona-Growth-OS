"""Prints one self-contained HTML page with the installed Edge, without a window and without internet access."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path
from threading import Lock

from app.core.errors import UnavailableError

SECONDS = 60
_one_at_a_time = Lock()


def find_edge() -> Path | None:
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base and (path := Path(base) / "Microsoft/Edge/Application/msedge.exe").is_file():
            return path
    found = shutil.which("msedge") or shutil.which("microsoft-edge")
    return Path(found) if found else None


def print_one_page(html: str) -> bytes:
    """The PDF, or an error if it is not exactly one page: longer texts must not slip onto a second page unnoticed."""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    edge = find_edge()
    if edge is None:
        raise UnavailableError("Microsoft Edge was not found on this computer. Open the print view and print it from your browser.")
    with _one_at_a_time, tempfile.TemporaryDirectory(prefix="bb-plan-", ignore_cleanup_errors=True) as folder:
        source, target = Path(folder) / "plan.html", Path(folder) / "plan.pdf"
        source.write_text(html, encoding="utf-8")
        command = [
            str(edge), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync",
            "--disable-background-networking", "--disable-component-update", "--host-resolver-rules=MAP * ~NOTFOUND",
            f"--user-data-dir={Path(folder) / 'profile'}", "--no-pdf-header-footer", f"--print-to-pdf={target}", source.as_uri(),
        ]
        try:
            subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=SECONDS, check=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = target.read_bytes()
            pages = len(PdfReader(BytesIO(data)).pages)
        except (OSError, subprocess.SubprocessError, PyPdfError) as exc:
            raise UnavailableError("Edge could not write the PDF. Open the print view and print it from your browser.") from exc
    if pages != 1:
        raise UnavailableError(f"The plan needs {pages} pages instead of one. Shorten the texts in config/economics.yaml.")
    return data
