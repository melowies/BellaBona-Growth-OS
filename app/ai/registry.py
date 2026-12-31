"""Creates the configured provider on demand. Nothing here runs at start-up."""

from __future__ import annotations

from collections.abc import Callable

import httpx

from app.ai.base import AIProvider, HealthStatus, ProviderHealth
from app.ai.errors import AIDisabledError
from app.ai.ollama import OllamaProvider
from app.ai.request_log import REQUEST_LOG_FILE, RequestLog
from app.core.config_loader import ProvidersConfig
from app.settings import Settings


def create_provider(
    providers: ProvidersConfig,
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> AIProvider:
    """Return the active provider without contacting it. Raises AIDisabledError in disabled mode.

    `should_stop` is asked before every attempt of a request; if it says yes, AIInterrupted is raised."""
    if providers.mode == "disabled" or providers.active_model is None:
        raise AIDisabledError("AI is disabled in config/providers.yaml")
    # The configuration only accepts keys in LOCAL_PROVIDER_KEYS, and Ollama is the only one so far.
    return OllamaProvider(
        providers.local,
        providers.active_model,
        request_log=RequestLog(settings.resolved_log_dir / REQUEST_LOG_FILE),
        transport=transport,
        should_stop=should_stop,
    )


def check_health(
    providers: ProvidersConfig,
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
) -> ProviderHealth:
    """Health of the active provider, including "disabled". Never raises."""
    try:
        provider = create_provider(providers, settings, transport=transport)
    except AIDisabledError as exc:
        return ProviderHealth(status=HealthStatus.DISABLED, detail=exc.message)
    try:
        return provider.health()
    finally:
        provider.close()
