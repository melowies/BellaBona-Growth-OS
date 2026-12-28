"""Provider contract. A provider fetches raw candidates from one public source."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.discovery.config import DiscoveryConfig, ProviderSettings
from app.discovery.http import PoliteHttp
from app.discovery.types import ProviderResult


@dataclass
class ProviderContext:
    center_lat: float
    center_lon: float
    radius_km: float
    city_name: str
    http: PoliteHttp
    config: DiscoveryConfig
    settings: ProviderSettings
    # Blocks while the run is paused and raises DiscoveryInterrupted when it is cancelled.
    checkpoint: Callable[[], None] = lambda: None
    # Records a real execution event in the run log.
    emit: Callable[..., None] = lambda message, **data: None
    criteria: dict = field(default_factory=dict)


class DiscoveryProvider(Protocol):
    key: str
    label: str

    def discover(self, ctx: ProviderContext) -> ProviderResult: ...
