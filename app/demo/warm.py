"""Renders the main pages of the shared copy while the image is built: `python -m app.demo.warm`.

The free host has a tenth of a processor, so a first view would wait many seconds. The build machine has a whole one.
The shared copy never changes, and an image always holds the code, the data and the pages made from both.
"""

from __future__ import annotations

import pickle
import shutil
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config_loader import config_for_settings
from app.demo.guide import best_company
from app.demo.server import KEPT_PAGES_FILE, Demo, DemoConfig
from app.demo.store import FileStore

PAGES = ("/", "/discovery", "/companies", "/research", "/outreach", "/voice", "/crm", "/creative", "/lead-magnet", "/analytics", "/settings")


def warm(config: DemoConfig) -> int:
    run = Path(tempfile.mkdtemp())
    demo = Demo(FileStore(run / "store.db"), DemoConfig(seed=config.seed, run=run / "demo"))
    try:
        # Without a language cookie (the first visit), then with each language chosen.
        for language in (None, "de", "en"):
            with TestClient(demo) as client:
                if language:
                    client.cookies.set("bb_lang", language)
                company = best_company(demo.base.app, config_for_settings(demo.base.app.state.settings).cities.default_city)  # the second stop of the tour
                for page in (*PAGES, *([f"/companies/{company}"] if company else [])):
                    client.get(page).raise_for_status()
        (config.seed / KEPT_PAGES_FILE).write_bytes(pickle.dumps(dict(demo._pages)))
        return len(demo._pages)
    finally:
        demo.close()
        shutil.rmtree(run, ignore_errors=True)


if __name__ == "__main__":
    print(warm(DemoConfig()), "pages rendered")
