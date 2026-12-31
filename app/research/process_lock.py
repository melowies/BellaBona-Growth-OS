"""Only one process may open the research database for writing.

The installed SQLite (3.38.4) can damage a WAL database when several connections write and checkpoint at the same time.
The operating system releases the lock when the process ends, however it ends, so there is nothing to clean up.
"""

from __future__ import annotations

import os
from pathlib import Path

from app.core.errors import UnavailableError

if os.name == "nt":
    import msvcrt

    def _lock(handle: int) -> None:
        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
else:
    import fcntl

    def _lock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class ProcessLock:
    """Held from creation until `close()`. Raises UnavailableError if another holder has it."""

    def __init__(self, database: Path) -> None:
        database.parent.mkdir(parents=True, exist_ok=True)
        self._handle: int | None = os.open(database.with_name(database.name + ".lock"), os.O_RDWR | os.O_CREAT)
        try:
            _lock(self._handle)
        except OSError as exc:
            self.close()
            raise UnavailableError("Another process is using the research database. Stop the other copy of the application first") from exc

    def close(self) -> None:
        if self._handle is not None:
            os.close(self._handle)
            self._handle = None

    def __enter__(self) -> ProcessLock:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
