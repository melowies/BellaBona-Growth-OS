"""AI-generated advertising concepts for the public demo."""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.ai import AIError, StructuredRequest
from app.ai.errors import AIInvalidOutputError, AITimeoutError
from app.ai.workers_ai import WorkersAIProvider
from app.api.deps import get_settings_dep
from app.api.origin import require_own_origin
from app.core.config_loader import config_for_settings
from app.core.errors import ConfigurationError, NotFoundError
from app.modules.creative.concept import (
    Brief,
    _SYSTEM,
    brief_basis,
    brief_problems,
    build_prompt,
    painted_writing,
    pick_surprise_inputs,
    repeated_fields,
    safe_image_prompt,
    template_angle,
    template_brief,
    text_problems,
    with_field,
)
from app.modules.creative.claims import claim_problems
from app.modules.creative.config import load_creative_config
from app.modules.creative.image_prompt import ImageStyle, frame_image_prompt
from app.settings import Settings
from app.web.live import demo_only

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False, dependencies=[Depends(demo_only), Depends(require_own_origin)])
AppSettings = Annotated[Settings, Depends(get_settings_dep)]

TEXT_PER_HOUR = 20
# Model calls for one brief: a second try if the first answer is unusable, and one repair of refused fields.
MAX_TEXT_CALLS, MAX_FIRST_TRIES = 3, 2
_text_hits: dict[str, list[float]] = {}
_text_lock = threading.Lock()
IMAGE_PER_HOUR, IMAGE_PER_DAY = 6, 60
_image_hits: dict[str, list[float]] = {}
_image_global_hits: list[float] = []
_image_in_flight: set[str] = set()
_image_lock = threading.Lock()
_FIELDS = r"^(angle_title|insight|scenario|hook|headline|supporting_copy|cta|visual_direction|image_prompt)$"


class ConceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: Literal["generate", "surprise", "custom", "existing"] = "generate"
    persona: str = Field(default="", max_length=80, pattern=r"^[a-z0-9_]*$")
    city: str = Field(default="", max_length=60)
    objective: str = Field(default="enquiries", min_length=1, max_length=60)
    format: Literal["square", "portrait", "landscape", "carousel", "video"] = "portrait"
    language: Literal["de", "en"] = "de"
    custom_angle: str = Field(default="", max_length=200)
    angle: str = Field(default="", max_length=80, pattern=r"^[a-z0-9_]*$")
    avoid: list[Annotated[str, Field(max_length=90)]] = Field(default_factory=list, max_length=36)
    field: str | None = Field(default=None, pattern=_FIELDS)
    brief: Brief | None = None


class ImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    prompt: str = Field(min_length=1, max_length=400)
    style: ImageStyle
    language: Literal["de", "en"] = "de"
    seed: int | None = Field(default=None, ge=0, le=9_007_199_254_740_991)


def _take_limit(client: str, now: float) -> tuple[bool, int]:
    with _text_lock:
        for key in [key for key, hits in _text_hits.items() if not hits or now - hits[-1] >= 86_400]:
            del _text_hits[key]
        own = [at for at in _text_hits.get(client, []) if now - at < 3600]
        if len(own) >= TEXT_PER_HOUR:
            return True, 0
        own.append(now)
        _text_hits[client] = own
        return False, TEXT_PER_HOUR - len(own)


def _left(client: str, now: float) -> int:
    with _text_lock:
        return max(0, TEXT_PER_HOUR - sum(now - at < 3600 for at in _text_hits.get(client, [])))


def _reserve_image(client: str, now: float) -> str | None:
    with _image_lock:
        for key, hits in list(_image_hits.items()):
            recent = [at for at in hits if now - at < 86_400]
            if recent:
                _image_hits[key] = recent
            else:
                del _image_hits[key]
        _image_global_hits[:] = [at for at in _image_global_hits if now - at < 86_400]

        if client in _image_in_flight:
            return "capacity"
        own = [at for at in _image_hits.get(client, []) if now - at < 3600]
        if len(own) >= IMAGE_PER_HOUR:
            return "visitor_limit"
        if len(_image_global_hits) >= IMAGE_PER_DAY:
            return "daily_limit"

        own.append(now)
        _image_hits[client] = own
        _image_global_hits.append(now)
        _image_in_flight.add(client)
        return None


def _images_left(client: str, now: float) -> int:
    with _image_lock:
        own = sum(now - at < 3600 for at in _image_hits.get(client, []))
        return max(0, min(IMAGE_PER_HOUR - own, IMAGE_PER_DAY - len(_image_global_hits)))


def _release_image(client: str) -> None:
    with _image_lock:
        _image_in_flight.discard(client)


def _creative_ai_on(settings: Settings) -> bool:
    return settings.app_env == "demo" and os.environ.get("DEMO_CREATIVE_AI") == "1"


def _response(
    brief: Brief,
    *,
    basis: dict[str, Any],
    source: str,
    model: str | None,
    seconds: float,
    neurons: int | None,
    replaced: list[dict[str, str]],
    left: int,
) -> dict[str, Any]:
    return {
        "brief": brief.model_dump(),
        "basis": basis,
        "source": source,
        "model": model,
        "seconds": round(seconds, 3),
        "neurons": neurons,
        "replaced": replaced,
        "left": left,
    }


@router.post("/creative-concept-live")
def creative_concept(body: ConceptRequest, request: Request, settings: AppSettings) -> Any:
    ai_enabled = _creative_ai_on(settings)

    app_config = config_for_settings(settings)
    creative = load_creative_config(settings, body.language)
    own_angle = None
    # One field of an existing brief keeps what the brief was made from, a surprise included.
    if body.mode == "surprise" and not body.field:
        persona, surprise_city, angle = pick_surprise_inputs(app_config, creative)
        city, own_angle = surprise_city.name, angle
    else:
        persona_key = body.persona or app_config.personas.personas[0].key
        try:
            persona = app_config.personas.get_persona(persona_key)
        except ConfigurationError as exc:
            raise NotFoundError("Unknown creative persona") from exc
        city = body.city or next(city.name for city in app_config.cities.cities if city.key == app_config.cities.default_city)
        if body.mode == "existing" and not body.angle:
            return JSONResponse({"detail": "Choose a configured angle."}, status_code=422)
        if body.angle and (body.mode == "existing" or body.field):
            try:
                own_angle = creative.angle(body.angle)
            except NotFoundError as exc:
                raise NotFoundError("Unknown creative angle") from exc

    # Generated and custom briefs are written without a configured angle; theirs only supplies the drawing and the offer fact.
    angle_context = own_angle if body.mode in ("existing", "surprise") else None
    custom_angle = body.custom_angle if body.mode == "custom" else ""
    if body.mode == "custom" and not custom_angle:
        return JSONResponse({"detail": "Enter a custom angle."}, status_code=422)
    if custom_angle and text_problems(custom_angle, creative):
        return JSONResponse({
            "detail": "This angle contains a claim an advert may not make.",
            "problems": text_problems(custom_angle, creative),
        }, status_code=422)

    client = request.headers.get("x-demo-client") or request.headers.get("cf-connecting-ip") or "unknown"
    now = time.monotonic()
    limited, left = _take_limit(client, now)
    if limited:
        return JSONResponse({"detail": "The public creative text limit is reached. Try again later.", "left": left}, status_code=429)

    brief_angle = own_angle or template_angle(creative, persona.key, body.avoid)
    basis = brief_basis(creative, brief_angle, persona.key, city)
    fallback = template_brief(creative, persona.key, angle=brief_angle)
    if body.field:
        if body.brief is None:
            return JSONResponse({"detail": "A current brief is required to regenerate one field."}, status_code=422)
        if problems := brief_problems(body.brief, creative):
            return JSONResponse({"detail": "The current brief is not valid.", "problems": problems}, status_code=422)
        initial = body.brief
        prepared = with_field(initial, body.field, fallback)
    else:
        initial = None
        prepared = fallback

    if not ai_enabled or (body.mode == "existing" and body.field is None):
        return _response(
            prepared, basis=basis, source="template", model=None, seconds=0, neurons=0, replaced=[], left=_left(client, time.monotonic())
        )

    provider = WorkersAIProvider.from_environment(max_retries=0)
    if provider is None:
        return _response(
            prepared, basis=basis, source="template", model=None, seconds=0, neurons=0, replaced=[], left=_left(client, time.monotonic())
        )

    prompt = build_prompt(
        persona,
        city=city,
        objective=body.objective,
        format=body.format,
        creative=creative,
        avoid=body.avoid,
        angle=angle_context,
        custom_angle=custom_angle,
    )
    temperature = 0.9 if body.mode == "surprise" else 0.7
    if body.field:
        prompt += (
            f"\n\nRegenerate only the field '{body.field}' in this brief, preserve every other field exactly, "
            f"and follow the schema:\n{initial.model_dump_json(ensure_ascii=False)}"
        )

    model: str | None = None
    seconds = 0.0
    neuron_total: int | None = 0  # None once the use of one call is not known
    replaced: list[dict[str, str]] = []
    rewritten: list[dict[str, str]] = []

    def ask(question: str, heat: float) -> Brief:
        nonlocal model, seconds, neuron_total
        started = time.monotonic()
        used: int | None = None
        try:
            result = provider.generate(StructuredRequest(
                prompt=question,
                output_model=Brief,
                system=_SYSTEM[body.language],
                task="creative_concept",
                max_output_tokens=900,
                temperature=heat,
                # The same seed gives the same answer, so a failed brief would fail again on every try.
                seed=random.randrange(1, 2**31),
                purpose="creative",
            ))
            used, model = result.metrics.neurons, result.model
        except AIError as exc:
            used = exc.details.get("neurons")
            raise
        finally:
            seconds += time.monotonic() - started
            neuron_total = None if used is None or neuron_total is None else neuron_total + used
        value = result.value
        if (thing := painted_writing(value.image_prompt)) and body.field in (None, "image_prompt"):
            value = value.model_copy(update={"image_prompt": safe_image_prompt(value.image_prompt)})
            rewritten[:] = [{"field": "image_prompt", "reason": f"would be painted with invented writing: '{thing}'"}]
        return value

    def problems_of(brief: Brief) -> dict[str, list[str]]:
        found = brief_problems(brief, creative)
        for name, reasons in repeated_fields(brief, body.avoid).items():
            found[name] = [*found.get(name, []), *reasons]
        return {name: reasons for name, reasons in found.items() if body.field in (None, name)}

    try:
        for calls in range(1, MAX_FIRST_TRIES + 1):
            try:
                candidate = ask(prompt, temperature)
                break
            except AIError as exc:
                logger.info("Creative concept generation failed (%s), try %d", exc.code, calls)
                # Only an unusable answer is worth another try. Without capacity or in time there will be none.
                if calls == MAX_FIRST_TRIES or not isinstance(exc, AIInvalidOutputError):
                    return _response(prepared, basis=basis, source="template", model=None, seconds=seconds, neurons=neuron_total,
                                     replaced=[], left=_left(client, time.monotonic()))

        if body.field:
            candidate = with_field(initial, body.field, candidate)

        # All refused fields are repaired in one call, never one call each.
        if (problems := problems_of(candidate)) and calls < MAX_TEXT_CALLS:
            reasons = "\n".join(f"The field '{name}' was rejected: {'; '.join(why)}." for name, why in problems.items())
            retry_prompt = (
                f"{prompt}\n\n{reasons}\nWrite new text for these fields only and preserve every other field exactly. Current brief:\n"
                f"{candidate.model_dump_json(ensure_ascii=False)}"
            )
            try:
                retry = ask(retry_prompt, max(temperature, 0.8))
                for name in problems:
                    candidate = with_field(candidate, name, retry)
                problems = problems_of(candidate)
            except AIError as exc:
                problems = {name: [*why, f"retry unavailable: {exc.code}"] for name, why in problems.items()}
        for name, why in problems.items():
            candidate = with_field(candidate, name, fallback)
            replaced.append({"field": name, "reason": "; ".join(why)})
        replaced += [item for item in rewritten if item["field"] not in problems]

        return _response(
            candidate,
            basis=basis,
            source="ai",
            model=model,
            seconds=seconds,
            neurons=neuron_total,
            replaced=replaced,
            left=_left(client, time.monotonic()),
        )
    finally:
        provider.close()


@router.post("/creative-image-live")
def creative_image(body: ImageRequest, request: Request, settings: AppSettings) -> Any:
    if not _creative_ai_on(settings):
        return JSONResponse(
            {"detail": "AI image generation is not enabled.", "reason": "capacity"},
            status_code=503,
        )

    creative = load_creative_config(settings, body.language)
    if problems := claim_problems(body.prompt, creative):
        return JSONResponse({
            "detail": "This image prompt contains a claim an advert may not make.",
            "problems": problems,
        }, status_code=422)

    client = request.headers.get("x-demo-client") or request.headers.get("cf-connecting-ip") or "unknown"
    reason = _reserve_image(client, time.monotonic())
    if reason:
        return JSONResponse(
            {"detail": "The public creative image limit is reached. Try again later.", "reason": reason},
            status_code=429,
        )

    provider = None
    try:
        provider = WorkersAIProvider.from_environment(max_retries=0)
        if provider is None:
            return JSONResponse(
                {"detail": "AI image capacity is not available.", "reason": "capacity"},
                status_code=503,
            )

        framed_prompt = frame_image_prompt(safe_image_prompt(body.prompt), body.style)
        result = provider.generate_image(framed_prompt, seed=body.seed)
        return {
            "image": f"data:image/jpeg;base64,{result.image}",
            "model": result.model,
            "seconds": result.wall_seconds,
            "neurons": result.neurons,
            "seed": result.seed,
            "requested_seed": result.requested_seed,
            "left": _images_left(client, time.monotonic()),
        }
    except AITimeoutError:
        logger.info("Creative image generation took too long")
        return JSONResponse({"detail": "The AI image took too long.", "reason": "timeout"}, status_code=504)
    except AIError as exc:
        logger.info("Creative image generation failed (%s)", exc.code)
        gateway_status = exc.details.get("status")
        gateway_reason = exc.details.get("reason")
        reason = "daily_limit" if gateway_status == 429 and gateway_reason == "daily_limit" else "capacity"
        status_code = 429 if gateway_status == 429 else exc.http_status
        return JSONResponse(
            {"detail": "AI image capacity is not available.", "reason": reason},
            status_code=status_code,
        )
    finally:
        if provider is not None:
            provider.close()
        _release_image(client)
