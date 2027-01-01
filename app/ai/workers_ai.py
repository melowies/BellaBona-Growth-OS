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
import unicodedata
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, ValidationError

from app.ai.base import GenerationMetrics, HealthStatus, ProviderHealth, StructuredRequest, StructuredResult, T
from app.ai.errors import AIError, AIInputTooLongError, AIInvalidOutputError, AITimeoutError, AIUnavailableError

URL_VARIABLE, KEY_VARIABLE = "AI_GATEWAY_URL", "AI_GATEWAY_KEY"
DEFAULT_TIMEOUT_SECONDS = 40.0
MAX_IMAGE_RESPONSE_CHARS = 12_000_000
# Contact details are never a fact this application reads, so they do not leave the server.
_MAIL = re.compile(r"[\w.+-]+\s*(?:@|\(at\)|\[at\])\s*[\w-]+(?:\.[\w-]+)+", re.IGNORECASE)
_PHONE = re.compile(r"(?i)((?:tel|telefon|phone|fax|mobil|mobile|fon)\.?\s*:?\s*)\+?\d[\d \t()/.-]{5,}\d|\+\d{2}[\d \t()/.-]{7,}\d")
# An advert scene needs no address and no long number, so creative prompts also lose the formats that would be too broad
# for the pages of city research: numbers without a label or country code, and addresses written out in words.
_ANY_MAIL = re.compile(
    r"[^\s@\",;<>]{1,80}[ \t]*@[ \t]*[^\s@\",;<>]+"
    r"|[\w.+-]{1,80}\s*[(\[{]\s*(?:at|ät)\s*[)\]}]\s*[\w-]+(?:\s*(?:\.|[(\[{]\s*(?:dot|punkt)\s*[)\]}]|\b(?:dot|punkt)\b)\s*[\w-]+)*"
    r"|[\w.+-]{1,80}\s+(?:at|ät|bei)\s+[\w-]+(?:\.[\w-]+)*(?:\.|\s+(?:dot|punkt)\s+)[a-z]{2,}\b", re.IGNORECASE)
_BETWEEN_DIGITS = r"[ \t()/.\-‐–—·|]{0,4}"
_ANY_PHONE = re.compile(
    rf"\(?\b0[1-9]\d{{1,4}}\)?(?:[\s:,_•]|\\[nrt]){{1,3}}\d(?:{_BETWEEN_DIGITS}\d){{2,}}"  # an area code set apart by other marks
    rf"|\+?[ \t]?\(?\d(?:{_BETWEEN_DIGITS}\d){{5,}}")
_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")
_PLACEHOLDER = re.compile(r"\[(?:number|e-mail)\]")
# What gemma repeats when it copies the JSON schema around an otherwise finished answer.
_SCHEMA_KEYS = ("additionalProperties", "required", "title", "type", "description", "$defs", "$schema")
# The gateway refuses these before it books anything. Every other failure may have been charged.
_NOT_CHARGED = ("daily_limit", "rate_limit", "switched_off", "not_configured", "unauthorised", "bad_request", "too_large", "not_found")
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


@dataclass(frozen=True)
class ImageGenerationResult:
    image: str
    format: Literal["jpeg"]
    model: str
    neurons: float
    seed: int | None
    requested_seed: int | None
    wall_seconds: float


def without_contacts(text: str) -> str:
    return _PHONE.sub(lambda m: f"{m[1] or ''}[number]", _MAIL.sub("[e-mail]", text))


def without_any_contacts(text: str) -> str:
    """The stricter rule for creative prompts, which visitors write themselves."""
    # Copied text brings typographic spaces, hyphens and invisible characters, which would split a number or an address.
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    return without_contacts(_ANY_PHONE.sub(" [number]", _ANY_MAIL.sub("[e-mail]", text)))


def configured() -> bool:
    return bool(os.environ.get(URL_VARIABLE) and os.environ.get(KEY_VARIABLE))


def _creative_form(model: type[BaseModel]) -> str:
    """The wanted answer as a plain list of keys. Shown a JSON schema, gemma tends to copy it instead of filling it in,
    in German almost always. Lengths are asked below the real limit, because a model counts characters badly."""
    lines = []
    for name, rule in model.model_json_schema()["properties"].items():
        if choices := rule.get("enum"):
            lines.append(f"- {name}: one of {', '.join(choices)}")
        else:
            limit = rule.get("maxLength")
            lines.append(f"- {name}: text" + (f", at most {limit * 85 // 100} characters" if limit else ""))
    return "Answer with one JSON object and nothing else. It has exactly these keys, each with its finished value:\n" + "\n".join(lines)


def _added(first: int | None, second: int | None) -> int | None:
    """Neurons of two calls. None means that the use is not known."""
    return None if first is None or second is None else first + second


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
        if request.purpose == "creative":
            form = _creative_form(request.output_model)
        else:
            schema = json.dumps(request.output_model.model_json_schema(), ensure_ascii=False)
            form = f"Answer with one JSON object that follows this JSON schema:\n{schema}"
        system = f"{request.system or ''}\n\n{form}".strip()
        strip = without_any_contacts if request.purpose == "creative" else without_contacts
        prompt = strip(request.prompt).replace("<|", "< |")
        problem: AIInvalidOutputError | None = None
        spent: int | None = 0  # also reported when no answer is usable
        for attempt in range(1, self.max_retries + 2):
            try:
                body = self._ask(system, prompt, request, attempt)
            except AIError as exc:
                exc.details["neurons"] = _added(spent, 0 if exc.details.get("reason") in _NOT_CHARGED else None)
                raise
            spent = _added(spent, body.get("neurons"))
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
                prompt_tokens=body.get("prompt_tokens"), output_tokens=body.get("output_tokens"),
                neurons=body.get("neurons"))
            return StructuredResult(value=value, raw_text=str(body.get("text")), provider=self.key, model=self.model, metrics=metrics)
        assert problem is not None
        problem.details["neurons"] = spent
        raise problem

    def generate_image(
        self, prompt: str, *, steps: int = 4, seed: int | None = None
    ) -> ImageGenerationResult:
        if len(prompt) > 2_000:
            raise AIInputTooLongError("The image prompt is too long")
        if not 1 <= steps <= 4:
            raise ValueError("Image steps must be between 1 and 4")
        if seed is not None and (seed < 0 or seed > 9_007_199_254_740_991):
            raise ValueError("Image seed must be a non-negative safe integer")

        # Without the placeholders too: the image model might paint them as writing.
        prompt = _PLACEHOLDER.sub("", without_any_contacts(prompt))
        started = time.monotonic()
        try:
            response = self._client.post(
                "/v1/image", json={"prompt": prompt, "steps": steps, "seed": seed}
            )
        except httpx.ConnectTimeout as exc:
            raise AIUnavailableError("The AI gateway does not answer") from exc
        except httpx.TimeoutException as exc:
            raise AITimeoutError("The AI image took too long") from exc
        except httpx.HTTPError as exc:
            raise AIUnavailableError(
                f"The AI gateway does not answer ({type(exc).__name__})"
            ) from exc

        if response.status_code == 413:
            raise AIInputTooLongError("The image prompt is too long")
        if response.status_code != 200:
            try:
                body = response.json()
            except ValueError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            raise AIUnavailableError(
                "AI image capacity is not available",
                details={
                    "reason": str(body.get("error") or "unavailable")[:40],
                    "status": response.status_code,
                },
            )

        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError
        except ValueError as exc:
            raise AIUnavailableError(
                f"The AI gateway answered with HTTP {response.status_code}"
            ) from exc

        image = body.get("image")
        image_format = body.get("format")
        model = body.get("model")
        neurons = body.get("neurons")
        actual_seed = body.get("seed")
        requested_seed = body.get("requested_seed")
        if (
            not isinstance(image, str)
            or not image.startswith("/9j/")
            or len(image) > MAX_IMAGE_RESPONSE_CHARS
            or image_format != "jpeg"
            or not isinstance(model, str)
            or not isinstance(neurons, (int, float))
            or isinstance(neurons, bool)
            or (actual_seed is not None and not isinstance(actual_seed, int))
            or (requested_seed is not None and not isinstance(requested_seed, int))
        ):
            raise AIUnavailableError(
                "The AI gateway returned an invalid image",
                details={"reason": "invalid_image"},
            )
        return ImageGenerationResult(
            image=image,
            format="jpeg",
            model=model,
            neurons=float(neurons),
            seed=actual_seed,
            requested_seed=requested_seed,
            wall_seconds=round(time.monotonic() - started, 3),
        )

    def _ask(self, system: str, prompt: str, request: StructuredRequest[T], attempt: int) -> dict:
        payload = {
            "system": system, "prompt": prompt, "max_tokens": request.max_output_tokens,
            "temperature": request.temperature if attempt == 1 else max(request.temperature, 0.3),
            "seed": request.seed + attempt - 1, "purpose": request.purpose,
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
            raise AIInputTooLongError("The pages are too long for one question", details={"reason": "too_large"})
        if response.status_code != 200:
            raise AIUnavailableError("AI capacity is not available", details={"reason": str(body.get("error"))[:40]})
        return body

    def _parse(self, request: StructuredRequest[T], body: dict) -> T:
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise AIInvalidOutputError("The model returned no text")
        if body.get("cut_off"):
            raise AIInvalidOutputError("The answer was cut off", details={"cut_off": True})
        text = _FENCE.sub("", text)
        if request.purpose == "creative":
            text = self._without_schema_keys(text, request.output_model)
        try:
            return request.output_model.model_validate_json(text)
        except ValidationError as exc:
            raise AIInvalidOutputError("The answer does not match the requested schema", details={"problems": [
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False, include_url=False)[:5]]}) from exc

    @staticmethod
    def _without_schema_keys(text: str, model: type[BaseModel]) -> str:
        """Drops known schema keys beside the answer. Every other key and every field is still validated."""
        try:
            answer = json.loads(text)
        except ValueError:
            return text
        if not isinstance(answer, dict):
            return text
        return json.dumps({key: value for key, value in answer.items() if key in model.model_fields or key not in _SCHEMA_KEYS})
