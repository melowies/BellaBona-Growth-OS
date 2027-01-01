"""Drives the installed Edge without a window: one browser per creative, controlled over its local debugging port.

Nothing leaves this computer: pages are local files, and the browser cannot resolve any host name.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from app.core.errors import UnavailableError

START_SECONDS = 30.0
ANSWER_SECONDS = 60.0
_FLAGS = (
    "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--no-first-run", "--no-default-browser-check",
    "--disable-extensions", "--disable-sync", "--disable-background-networking", "--disable-component-update",
    "--force-color-profile=srgb", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0",
)


class RenderError(UnavailableError):
    code = "render_failed"


def find_edge() -> Path | None:
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(variable)
        if base and (path := Path(base) / "Microsoft/Edge/Application/msedge.exe").is_file():
            return path
    found = shutil.which("msedge") or shutil.which("microsoft-edge")
    return Path(found) if found else None


log = logging.getLogger("app.creative")


class Edge:
    """Use as a context manager. One page at a time; `open` replaces the page before it."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._socket: Any = None
        self._session: str | None = None
        self._number = 0
        self._profile = Path(tempfile.mkdtemp(prefix="bb-edge-"))

    def __enter__(self) -> Edge:
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _start(self) -> None:
        path = find_edge()
        if path is None:
            raise RenderError("Microsoft Edge was not found on this computer. It is needed to render creatives")
        self._process = subprocess.Popen(
            [str(path), *_FLAGS, f"--user-data-dir={self._profile}", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        port_file, deadline = self._profile / "DevToolsActivePort", time.monotonic() + START_SECONDS
        while True:
            try:
                port, address = port_file.read_text(encoding="utf-8").splitlines()[:2]
                break
            except (OSError, ValueError):  # not written yet, or only half of it
                if time.monotonic() > deadline:
                    raise RenderError(f"Edge did not start within {START_SECONDS:g} seconds") from None
                time.sleep(0.05)
        try:
            self._socket = connect(f"ws://127.0.0.1:{port}{address}", max_size=None, proxy=None, compression=None)
        except (OSError, WebSocketException) as exc:
            raise RenderError("Edge started but does not answer") from exc
        target = self._send("Target.createTarget", url="about:blank")["targetId"]
        self._session = self._send("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]

    def _send(self, method: str, **params: Any) -> dict[str, Any]:
        self._number += 1
        message: dict[str, Any] = {"id": self._number, "method": method, "params": params}
        if self._session:
            message["sessionId"] = self._session
        deadline = time.monotonic() + ANSWER_SECONDS
        try:
            self._socket.send(json.dumps(message))
            while True:  # events of the browser arrive on the same connection and are skipped
                answer = json.loads(self._socket.recv(timeout=max(0.1, deadline - time.monotonic())))
                if answer.get("id") == self._number:
                    break
        except (TimeoutError, OSError, WebSocketException) as exc:
            raise RenderError(f"Edge stopped answering ({method})") from exc
        if "error" in answer:
            raise RenderError(f"Edge refused {method}: {answer['error'].get('message', '')}")
        return answer["result"]

    # -------------------------------------------------------------------- page
    def open(self, page: Path, width: int, height: int) -> None:
        self._send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        self._send("Page.navigate", url=page.resolve().as_uri())
        deadline = time.monotonic() + ANSWER_SECONDS
        address = json.dumps(page.name)
        while not self.evaluate(f"document.readyState === 'complete' && decodeURI(location.pathname).endsWith('/' + {address})"):
            if time.monotonic() > deadline:
                raise RenderError("The template did not finish loading")
            time.sleep(0.02)
        self.evaluate("document.fonts.ready.then(() => true)")

    def evaluate(self, script: str) -> Any:
        result = self._send("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise RenderError(f"The template script failed: {result['exceptionDetails'].get('text', '')}")
        return result["result"].get("value")

    def screenshot(self, kind: str = "png", clip: tuple[int, int, int, int] | None = None) -> bytes:
        """The window, or the part `clip` of the page: left, top, width, height."""
        options: dict[str, Any] = {"quality": 94} if kind == "jpeg" else {}
        if clip:
            options["clip"] = {**dict(zip(("x", "y", "width", "height"), clip)), "scale": 1}
        return base64.b64decode(self._send("Page.captureScreenshot", format=kind, **options)["data"])

    def pdf(self) -> bytes:
        """One PDF page per page the style sheet defines with @page."""
        data = self._send("Page.printToPDF", printBackground=True, preferCSSPageSize=True,
                          marginTop=0, marginBottom=0, marginLeft=0, marginRight=0)
        return base64.b64decode(data["data"])

    def close(self) -> None:
        if self._socket is not None:
            self._session = None
            try:
                self._send("Browser.close")
            except RenderError:
                pass
            self._socket.close()
            self._socket = None
        if self._process is not None:
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
                try:
                    self._process.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    # The pictures are finished; a browser that is slow to end must not fail the creative.
                    log.warning("Edge did not end after it was killed")
            self._process = None
        for _ in range(20):  # helper processes of the browser hold files a moment longer
            shutil.rmtree(self._profile, ignore_errors=True)
            if not self._profile.exists():
                return
            time.sleep(0.1)
