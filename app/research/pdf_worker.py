"""Reads one PDF from standard input and writes its text by page as JSON. Runs in a process of its own, see pdf.py.

It must import nothing from the application: it is started in isolated mode and may be stopped at any time.
"""

import io
import json
import logging
import sys


def read(data: bytes, max_pages: int, max_chars: int) -> dict:
    from pypdf import PdfReader

    logging.disable(logging.CRITICAL)
    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        return {"status": "encrypted"}
    total = len(reader.pages)
    pages: list[str] = []
    used, failed = 0, 0
    for index in range(min(total, max_pages)):
        try:
            text = reader.pages[index].extract_text() or ""
        except Exception:  # one broken page keeps its number and stays empty
            text, failed = "", failed + 1
        text = text[: max_chars - used]
        pages.append(text)
        used += len(text)
        if used >= max_chars:
            break
    title = created = None
    try:
        info = reader.metadata
        title = str(info.title)[:300] if info and info.title else None
        created = info.creation_date.date().isoformat() if info and info.creation_date else None
    except Exception:  # metadata is optional and often malformed
        pass
    if pages and failed == len(pages):
        return {"status": "broken"}
    return {"status": "ok", "pages": pages, "total_pages": total, "failed_pages": failed, "title": title, "created": created}


if __name__ == "__main__":
    try:
        answer = read(sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2]))
    except BaseException as exc:  # including RecursionError and MemoryError from hostile files
        answer = {"status": "broken", "error": type(exc).__name__}
    sys.stdout.buffer.write(json.dumps(answer).encode("ascii"))
