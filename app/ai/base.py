"""The provider contract. Knows nothing about companies, cities or research."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class HealthStatus(str, Enum):
    OK = "ok"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    MODEL_MISSING = "model_missing"


@dataclass(frozen=True)
class ProviderHealth:
    status: HealthStatus
    provider: str | None = None
    model: str | None = None
    detail: str = ""
    runtime_version: str | None = None
    # Only known while the model is loaded: 1.0 = entirely on the GPU, 0.0 = entirely on the CPU.
    gpu_fraction: float | None = None
    loaded_bytes: int | None = None
    loaded_context_tokens: int | None = None

    @property
    def ok(self) -> bool:
        return self.status is HealthStatus.OK


@dataclass(frozen=True)
class StructuredRequest(Generic[T]):
    """One question whose answer must validate as `output_model`."""

    prompt: str
    output_model: type[T]
    system: str | None = None
    # Short label for the request log, for example "headcount". Never put page text here.
    task: str = "generate"
    max_output_tokens: int = 1024
    temperature: float = 0.0
    seed: int = 7
    # An answer that hits the token limit mostly hits it again. A caller that can split its question sets this to False.
    retry_cut_off: bool = True
    purpose: Literal["research", "creative"] = "research"


@dataclass(frozen=True)
class GenerationMetrics:
    """Runtime measurements of the accepted attempt, except `attempts` and `wall_seconds` (whole call)."""

    attempts: int
    wall_seconds: float
    prompt_tokens: int | None = None
    cached_prompt_tokens: int | None = None
    output_tokens: int | None = None
    load_seconds: float | None = None
    prompt_seconds: float | None = None
    output_seconds: float | None = None
    neurons: int | None = None

    @property
    def output_tokens_per_second(self) -> float | None:
        if not self.output_tokens or not self.output_seconds:
            return None
        return self.output_tokens / self.output_seconds


@dataclass(frozen=True)
class StructuredResult(Generic[T]):
    value: T
    raw_text: str
    provider: str
    model: str
    metrics: GenerationMetrics


class AIProvider(Protocol):
    key: str
    model: str

    def health(self) -> ProviderHealth:
        """Report the state of the runtime. Never raises and never loads the model."""
        ...

    def generate(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        """Return a validated answer or raise an AIError."""
        ...

    def close(self) -> None: ...
