"""Local AI runtime: provider interface, Ollama adapter and request log."""

from app.ai.base import (
    AIProvider,
    GenerationMetrics,
    HealthStatus,
    ProviderHealth,
    StructuredRequest,
    StructuredResult,
)
from app.ai.errors import (
    AIDisabledError,
    AIError,
    AIInputTooLongError,
    AIInterrupted,
    AIInvalidOutputError,
    AIModelMissingError,
    AITimeoutError,
    AIUnavailableError,
)
from app.ai.registry import check_health, create_provider

__all__ = [
    "AIDisabledError",
    "AIError",
    "AIInputTooLongError",
    "AIInterrupted",
    "AIInvalidOutputError",
    "AIModelMissingError",
    "AIProvider",
    "AITimeoutError",
    "AIUnavailableError",
    "GenerationMetrics",
    "HealthStatus",
    "ProviderHealth",
    "StructuredRequest",
    "StructuredResult",
    "check_health",
    "create_provider",
]
