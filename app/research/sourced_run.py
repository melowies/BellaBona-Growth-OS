"""Runs the import of a source file: pages are fetched politely, addresses located with Nominatim."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from app.db.models import Campaign, Company
from app.db.session import create_engine_from_settings, create_session_factory
from app.discovery.config import load_discovery_config
from app.discovery.geo import NOMINATIM_URL
from app.discovery.http import FetchError
from app.research.config import load_research_config
from app.research.sourced import Importer, Outcome, page_text, read_rows
from app.research.sources.website import research_http
from app.research.store import ResearchStore, research_db_path
from app.settings import get_settings


def import_sources(path: Path, city: str) -> list[Outcome]:
    settings = get_settings()
    limits = load_research_config(settings).limits
    rows = read_rows(path)
    engine = create_engine_from_settings(settings)
    store = ResearchStore(research_db_path(settings), live_db=settings.sqlite_path())
    http = research_http(load_discovery_config(settings).http, store)

    def fetch(url: str) -> tuple[str, str]:
        try:
            page = http.get_if_allowed(url, provider="sourced", cache=False, max_bytes=limits.pdf_bytes, truncate=False)
        except FetchError as error:
            return "", f"not fetched: {error}"
        content = page.content or page.text.encode("utf-8")
        try:
            text, reserved = page_text(content, page.url, limits)
        except Exception as error:  # a broken file refuses its rows, not the whole import
            return "", f"not readable: {error}"
        return ("", "the page reserves text and data mining") if reserved else (text, "")

    def locate(street: str, postcode: str, town: str) -> tuple[float, float] | None:
        if not (street and town):
            return None
        query = f"{street}, {postcode} {town}, Germany".replace("  ", " ")
        try:
            answer = http.get(NOMINATIM_URL, provider="nominatim", params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "de"}, min_interval=1.1, ttl_hours=24 * 90)
            found = json.loads(answer.text)
        except (FetchError, ValueError):
            return None
        return (float(found[0]["lat"]), float(found[0]["lon"])) if found else None

    try:
        with create_session_factory(engine)() as session:
            campaign = session.scalar(select(Campaign.id).where(Campaign.city == city))
            if campaign is None:
                raise ValueError(f"no campaign for the city {city}")
            importer = Importer(session, campaign, fetch, locate)
            results = [importer.add(line, row) for line, row in enumerate(rows, start=2)]
            for number in sorted({int(r.detail) for r in results if r.detail.isdigit()}):
                company = session.get(Company, number)
                store.remember_company(company.id, company.name, company.website)
            return results
    finally:
        http.close()
        store.close()
        engine.dispose()
