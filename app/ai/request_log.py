"""One JSON line per provider call: sizes, timings and outcome, never the prompt or the answer."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)

REQUEST_LOG_FILE = "ai_requests.jsonl"


class RequestLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, **fields: Any) -> None:
        entry = {"at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields}
        logger.info(
            "AI request task=%s model=%s outcome=%s attempts=%s seconds=%s",
            fields.get("task"), fields.get("model"), fields.get("outcome"),
            fields.get("attempts"), fields.get("wall_seconds"),
        )
        if self.path is None:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:  # a full or locked log must not fail the request
            logger.warning("Could not write the AI request log: %s", exc)
