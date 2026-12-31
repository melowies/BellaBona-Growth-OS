"""Ollama adapter: talks to a runtime on this machine over its HTTP API."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import ValidationError

from app.ai.base import (
    GenerationMetrics,
    HealthStatus,
    ProviderHealth,
    StructuredRequest,
    StructuredResult,
    T,
)
from app.ai.errors import (
    AIError,
    AIInputTooLongError,
    AIInterrupted,
    AIInvalidOutputError,
    AIModelMissingError,
    AITimeoutError,
    AIUnavailableError,
)
from app.ai.request_log import RequestLog
from app.core.config_loader import LocalRuntimeConfig

HEALTH_TIMEOUT_SECONDS = 3.0
CONNECT_TIMEOUT_SECONDS = 3.0
BACKOFF_SECONDS = 0.5
# Attempts after an invalid answer need some randomness, or they would repeat it.
RETRY_TEMPERATURE = 0.3
_NANOSECONDS = 1e9


class OllamaProvider:
    key = "ollama"

    def __init__(
        self,
        config: LocalRuntimeConfig,
        model: str,
        *,
        request_log: RequestLog | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.model = model
        self._log = request_log or RequestLog(None)
        self._sleep = sleep
        self._should_stop = should_stop or (lambda: False)
        # Proxy variables and redirects could carry page text off this machine, so both are off.
        self._client = httpx.Client(
            base_url=config.base_url,
            timeout=httpx.Timeout(config.timeout_seconds, connect=CONNECT_TIMEOUT_SECONDS),
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------------- health
    def health(self) -> ProviderHealth:
        try:
            version = str(self._get_json("/api/version").get("version") or "")
            installed = self._find_model(self._get_json("/api/tags"))
            if installed is None or _is_remote(installed):
                reason = "is not downloaded" if installed is None else "is a cloud model, not a local one"
                return self._health(
                    HealthStatus.MODEL_MISSING, f"Model '{self.model}' {reason}", runtime_version=version
                )
            loaded = self._find_model(self._get_json("/api/ps")) or {}
        except (httpx.HTTPError, ValueError) as exc:
            return self._health(
                HealthStatus.UNAVAILABLE, f"No Ollama at {self.config.base_url} ({type(exc).__name__})"
            )
        size, in_vram = loaded.get("size"), loaded.get("size_vram")
        return self._health(
            HealthStatus.OK,
            "Model loaded" if loaded else "Model downloaded, not loaded",
            runtime_version=version,
            gpu_fraction=round(in_vram / size, 3) if size and in_vram is not None else None,
            loaded_bytes=size,
            loaded_context_tokens=loaded.get("context_length"),
        )

    def _health(self, status: HealthStatus, detail: str, **fields: Any) -> ProviderHealth:
        return ProviderHealth(status=status, provider=self.key, model=self.model, detail=detail, **fields)

    def _get_json(self, path: str) -> dict[str, Any]:
        response = self._client.get(path, timeout=HEALTH_TIMEOUT_SECONDS)
        response.raise_for_status()
        return _json_object(response)

    def _find_model(self, listing: dict[str, Any]) -> dict[str, Any] | None:
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        for entry in listing.get("models") or []:
            if isinstance(entry, dict) and wanted in (entry.get("name"), entry.get("model")):
                return entry
        return None

    # ----------------------------------------------------------------- generate
    def generate(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        started = time.monotonic()
        attempts = 0
        error: AIError | None = None
        while attempts <= self.config.max_retries:
            if isinstance(error, AIUnavailableError):
                self._sleep(BACKOFF_SECONDS * 2 ** (attempts - 1))
            if self._should_stop():
                raise AIInterrupted()
            attempts += 1
            try:
                body = self._chat(request, attempts, after_invalid=isinstance(error, AIInvalidOutputError))
                text, value = self._parse(request, body)
            except (AIUnavailableError, AIInvalidOutputError) as exc:
                error = exc
                if not request.retry_cut_off and exc.details.get("cut_off"):
                    break
                continue
            except AIError as exc:  # timeout, missing model, too long: the same request would fail again
                error = exc
                break
            metrics = _metrics(body, attempts, time.monotonic() - started)
            self._record(request, "ok", attempts, metrics.wall_seconds, metrics)
            return StructuredResult(
                value=value, raw_text=text, provider=self.key, model=self.model, metrics=metrics
            )
        assert error is not None
        error.details["attempts"] = attempts
        self._record(request, error.code, attempts, time.monotonic() - started)
        raise error

    def _chat(self, request: StructuredRequest[T], attempt: int, *, after_invalid: bool) -> dict[str, Any]:
        schema = request.output_model.model_json_schema()
        # `format` only constrains the syntax. The model sees field descriptions only if they are in the prompt.
        system = (
            f"{request.system or ''}\n\nAnswer with one JSON object that follows this JSON schema:\n"
            f"{json.dumps(schema, ensure_ascii=False)}"
        ).strip()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": _without_control_tokens(request.prompt)},
        ]
        temperature = max(request.temperature, RETRY_TEMPERATURE) if after_invalid else request.temperature
        payload = {
            "model": self.model,
            "messages": messages,
            "format": schema,
            "stream": False,
            "think": False,
            # Fail instead of silently dropping the start of the prompt.
            "truncate": False,
            "shift": False,
            "keep_alive": self.config.keep_alive,
            "options": {
                "num_ctx": self.config.context_tokens,
                "num_predict": request.max_output_tokens,
                "temperature": temperature,
                "seed": request.seed + attempt - 1,
                # Models ship with chat defaults. A repetition penalty works against copying a quotation.
                "presence_penalty": 0.0,
                "frequency_penalty": 0.0,
                "repeat_penalty": 1.0,
            },
        }
        try:
            response = self._client.post("/api/chat", json=payload)
        except httpx.ConnectTimeout as exc:
            raise AIUnavailableError(f"No Ollama at {self.config.base_url}") from exc
        except httpx.TimeoutException as exc:
            raise AITimeoutError(f"No answer within {self.config.timeout_seconds:g} seconds") from exc
        except httpx.HTTPError as exc:
            raise AIUnavailableError(f"No Ollama at {self.config.base_url} ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise self._status_error(response)
        try:
            return _json_object(response)
        except ValueError as exc:
            raise AIUnavailableError("The runtime returned an unreadable response") from exc

    def _status_error(self, response: httpx.Response) -> AIError:
        try:
            message = str(_json_object(response).get("error") or "")[:300]
        except ValueError:
            message = ""
        status = response.status_code
        if status == 404:
            return AIModelMissingError(f"Model '{self.model}' is not downloaded")
        if status == 400 and "context" in message.lower():
            return AIInputTooLongError(
                f"The prompt does not fit {self.config.context_tokens} tokens", details={"runtime": message}
            )
        if status >= 500 or status == 429:
            return AIUnavailableError(f"The runtime failed with HTTP {status}", details={"runtime": message})
        # Any other 4xx (or a refused redirect) is a request the runtime will not accept on a retry either.
        return AIError(f"The runtime rejected the request with HTTP {status}", details={"runtime": message})

    def _parse(self, request: StructuredRequest[T], body: dict[str, Any]) -> tuple[str, T]:
        message = body.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise AIInvalidOutputError("The model returned no text")
        if body.get("done_reason") == "length":
            raise AIInvalidOutputError(f"The answer was cut off at {request.max_output_tokens} tokens", details={"cut_off": True})
        try:
            return text, request.output_model.model_validate_json(text)
        except ValidationError as exc:
            problems = [
                f"{'.'.join(map(str, item['loc'])) or 'answer'}: {item['msg']}"
                for item in exc.errors(include_input=False, include_url=False)[:5]
            ]
            raise AIInvalidOutputError(
                "The answer does not match the requested schema", details={"problems": problems}
            ) from exc

    def _record(
        self,
        request: StructuredRequest[T],
        outcome: str,
        attempts: int,
        wall_seconds: float,
        metrics: GenerationMetrics | None = None,
    ) -> None:
        fields: dict[str, Any] = {}
        if metrics is not None:
            fields = {
                "prompt_tokens": metrics.prompt_tokens,
                "cached_prompt_tokens": metrics.cached_prompt_tokens,
                "output_tokens": metrics.output_tokens,
                "load_seconds": metrics.load_seconds,
                "prompt_seconds": metrics.prompt_seconds,
                "output_seconds": metrics.output_seconds,
            }
        self._log.write(
            provider=self.key, model=self.model, task=request.task, schema=request.output_model.__name__,
            outcome=outcome, attempts=attempts, wall_seconds=round(wall_seconds, 3),
            prompt_chars=len(request.prompt) + len(request.system or ""), **fields,
        )


def _without_control_tokens(text: str) -> str:
    """The runtime honours tokens such as <|im_end|> inside a message, so page text could forge a system turn."""
    return text.replace("<|", "< |")


def _is_remote(entry: dict[str, Any]) -> bool:
    return bool(entry.get("remote_host") or entry.get("remote_model"))


def _json_object(response: httpx.Response) -> dict[str, Any]:
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def _metrics(body: dict[str, Any], attempts: int, wall_seconds: float) -> GenerationMetrics:
    def seconds(key: str) -> float | None:
        value = body.get(key)
        return round(value / _NANOSECONDS, 4) if value is not None else None

    return GenerationMetrics(
        attempts=attempts,
        wall_seconds=round(wall_seconds, 3),
        prompt_tokens=body.get("prompt_eval_count"),
        cached_prompt_tokens=body.get("prompt_eval_cached_count"),
        output_tokens=body.get("eval_count"),
        load_seconds=seconds("load_duration"),
        prompt_seconds=seconds("prompt_eval_duration"),
        output_seconds=seconds("eval_duration"),
    )
