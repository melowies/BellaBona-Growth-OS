"""Cloudflare Workers AI, reached through the demo's own gateway (deploy/ai-gateway). Used by the public demo only.

The application on this computer keeps its local model. Here the address and one shared key come from the environment of
the server; no Cloudflare API token exists on the host and nothing of this reaches the browser. The gateway fixes the
model and the daily budget. When it refuses or cannot be reached, AIUnavailableError is raised and the caller goes on
with the rules alone.
"""

from __future__ import annotations

import json
import os
import re
import time

import httpx
from pydantic import ValidationError

from app.ai.base import GenerationMetrics, HealthStatus, ProviderHealth, StructuredRequest, StructuredResult, T
from app.ai.errors import AIError, AIInputTooLongError, AIInvalidOutputError, AITimeoutError, AIUnavailableError

URL_VARIABLE, KEY_VARIABLE = "AI_GATEWAY_URL", "AI_GATEWAY_KEY"
DEFAULT_TIMEOUT_SECONDS = 40.0
# Contact details are never a fact this application reads, so they do not leave the server.
_MAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\.[\w-]+)+", re.IGNORECASE)
_PHONE = re.compile(r"(?i)((?:tel|telefon|phone|fax|mobil|mobile|fon)\.?\s*:?\s*)\+?\d[\d \t()/.-]{5,}\d|\+\d{2}[\d \t()/.-]{7,}\d")
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def without_contacts(text: str) -> str:
    return _PHONE.sub(lambda m: f"{m[1] or ''}[number]", _MAIL.sub("[e-mail]", text))


def configured() -> bool:
    return bool(os.environ.get(URL_VARIABLE) and os.environ.get(KEY_VARIABLE))


class WorkersAIProvider:
    key = "workers_ai"

    def __init__(
        self, url: str, api_key: str, *, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS, max_retries: int = 1,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
            raise AIUnavailableError("The AI gateway must be reached over HTTPS")
        self.model = "workers-ai"  # the gateway decides; its answer names the model
        self.max_retries = max_retries
        self._client = httpx.Client(
            base_url=url.rstrip("/"), headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout_seconds,
            trust_env=False, follow_redirects=False, transport=transport,
        )

    @classmethod
    def from_environment(cls, **options) -> WorkersAIProvider | None:
        if not configured():
            return None
        try:
            return cls(os.environ[URL_VARIABLE], os.environ[KEY_VARIABLE], **options)
        except AIError:
            return None

    def close(self) -> None:
        self._client.close()

    def health(self) -> ProviderHealth:
        try:
            answer = self._client.get("/v1/status", timeout=5)
            answer.raise_for_status()
            self.model = str(answer.json()["model"])
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return ProviderHealth(HealthStatus.UNAVAILABLE, self.key, self.model, f"The AI gateway does not answer ({type(exc).__name__})")
        return ProviderHealth(HealthStatus.OK, self.key, self.model, "Reachable")

    def generate(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        started = time.monotonic()
        schema = json.dumps(request.output_model.model_json_schema(), ensure_ascii=False)
        system = f"{request.system or ''}\n\nAnswer with one JSON object that follows this JSON schema:\n{schema}".strip()
        prompt = without_contacts(request.prompt).replace("<|", "< |")
        problem: AIInvalidOutputError | None = None
        for attempt in range(1, self.max_retries + 2):
            body = self._ask(system, prompt, request, attempt)
            self.model = str(body.get("model") or self.model)
            try:
                value = self._parse(request, body)
            except AIInvalidOutputError as exc:
                problem = exc
                if exc.details.get("cut_off") and not request.retry_cut_off:
                    break
                continue
            metrics = GenerationMetrics(
                attempts=attempt, wall_seconds=round(time.monotonic() - started, 3),
                prompt_tokens=body.get("prompt_tokens"), output_tokens=body.get("output_tokens"))
            return StructuredResult(value=value, raw_text=str(body.get("text")), provider=self.key, model=self.model, metrics=metrics)
        assert problem is not None
        raise problem

    def _ask(self, system: str, prompt: str, request: StructuredRequest[T], attempt: int) -> dict:
        payload = {
            "system": system, "prompt": prompt, "max_tokens": request.max_output_tokens,
            "temperature": request.temperature if attempt == 1 else max(request.temperature, 0.3), "seed": request.seed + attempt - 1,
        }
        try:
            response = self._client.post("/v1/generate", json=payload)
        except httpx.ConnectTimeout as exc:
            raise AIUnavailableError("The AI gateway does not answer") from exc
        except httpx.TimeoutException as exc:
            raise AITimeoutError("The AI answer took too long") from exc
        except httpx.HTTPError as exc:
            raise AIUnavailableError(f"The AI gateway does not answer ({type(exc).__name__})") from exc
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError
        except ValueError as exc:
            raise AIUnavailableError(f"The AI gateway answered with HTTP {response.status_code}") from exc
        if response.status_code == 413:
            raise AIInputTooLongError("The pages are too long for one question")
        if response.status_code != 200:
            raise AIUnavailableError("AI capacity is not available", details={"reason": str(body.get("error"))[:40]})
        return body

    def _parse(self, request: StructuredRequest[T], body: dict) -> T:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise AIInvalidOutputError("The model returned no text")
        if body.get("cut_off"):
            raise AIInvalidOutputError("The answer was cut off", details={"cut_off": True})
        try:
            return request.output_model.model_validate_json(_FENCE.sub("", text))
        except ValidationError as exc:
            raise AIInvalidOutputError("The answer does not match the requested schema", details={"problems": [
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False, include_url=False)[:5]]}) from exc
