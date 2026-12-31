"""Builds the sources that config/research.yaml and config/cities.yaml switch on. One that is off has no code."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from app.core.config_loader import CityConfig
from app.core.errors import ConfigurationError
from app.discovery.http import PoliteHttp
from app.research import domains
from app.research.config import Budget, ResearchConfig, SourceSettings
from app.research.documents import LiveCache
from app.research.sources import gleif, portal, search, website
from app.research.sources.base import Source, SourceInfo
from app.research.sources.thirdparty import Allowance
from app.research.store import ResearchStore


def _wanted(config: ResearchConfig, read_by: str, known: Iterable[str]) -> list[str]:
    wanted = [key for key, source in config.sources.items() if source.enabled and source.read_by == read_by]
    if unknown := [key for key in wanted if key not in known and config.sources[key].adapter is None]:
        raise ConfigurationError(f"No program part reads these sources, so they cannot be switched on: {', '.join(unknown)}")
    return wanted


def build_sources(http: PoliteHttp, store: ResearchStore, config: ResearchConfig, *, live: LiveCache | None = None) -> list[Source]:
    """In the order of the configuration, so the company's own website comes first."""
    adapters = {
        website.KEY: lambda: website.WebsiteSource(http, store, config, live=live),
        gleif.KEY: lambda: gleif.GleifSource(http, store, config),
    }
    return [adapters[key]() for key in _wanted(config, "research", adapters)]


def build_search_sources(
    http: PoliteHttp, store: ResearchStore, config: ResearchConfig, budget: Budget, cities: Iterable[CityConfig] = (),
    twins: Sequence[domains.Candidate] = (),
) -> list[Source]:
    """What is read outside the website of one company: its job portal, the sources of its cities, then the general ones."""
    allowance = Allowance(budget.search_queries, budget.third_party_pages)
    adapters = {
        portal.KEY: lambda: portal.JobPortalSource(http, store, config, allowance),
        domains.KEY: lambda: domains.DomainFinder(http, store, config, twins),
    }
    wanted = _wanted(config, "search", adapters)
    local = {key: source for key, source in city_sources(cities).items() if source.enabled}
    searched = local | {key: config.sources[key] for key in wanted if key not in adapters}
    return [
        *(adapters[key]() for key in wanted if key in adapters and key != domains.KEY),
        *(search.SearchSource(key, settings, http, store, config, allowance) for key, settings in searched.items()),
        *(adapters[key]() for key in wanted if key == domains.KEY),  # last, because an article found may link to the website
    ]


def city_sources(cities: Iterable[CityConfig]) -> dict[str, SourceSettings]:
    """The sources of these cities, on and off."""
    found: dict[str, SourceSettings] = {}
    for city in cities:
        found |= {key: SourceSettings(enabled=True, read_by="search", **s.model_dump()) for key, s in city.search_sources.items()}
        found |= {key: SourceSettings(**s.model_dump()) for key, s in city.disabled_sources.items()}
    return found


def source_register(config: ResearchConfig, cities: Iterable[CityConfig] = ()) -> list[SourceInfo]:
    """Every known source, on or off, with its licence or the reason why it is off."""
    return [SourceInfo.from_settings(key, source) for key, source in (*config.sources.items(), *city_sources(cities).items())]
