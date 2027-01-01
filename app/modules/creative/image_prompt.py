"""Style presets and a fixed safety frame for generated creative images."""

from __future__ import annotations

from typing import Literal

ImageStyle = Literal[
    "realistic_photo",
    "editorial_food",
    "minimalist",
    "illustration",
    "cinematic",
    "surprise",
]

IMAGE_STYLE_PROMPTS: dict[ImageStyle, str] = {
    "realistic_photo": (
        "Natural, realistic lifestyle photography with believable light, textures, "
        "and candid office details"
    ),
    "editorial_food": (
        "Premium editorial food photography with appetising natural light, tactile "
        "ingredients, and a considered magazine composition"
    ),
    "minimalist": (
        "Minimalist still-life photography with a calm neutral palette, simple forms, "
        "and generous uncluttered negative space"
    ),
    "illustration": (
        "Warm contemporary editorial illustration with clear shapes, restrained "
        "texture, and a friendly human touch"
    ),
    "cinematic": (
        "Cinematic still photography with atmospheric natural light, rich depth, "
        "and a composed film-like frame"
    ),
    "surprise": (
        "A tasteful, unexpected visual interpretation with an unusual composition "
        "and a coherent, polished art direction"
    ),
}

_IMAGE_FRAME = (
    "Create an image only: natural daylight, vibrant fresh food colours, professional commercial food "
    "photography, realistic textures and appetising ingredients, an intentional editorial composition, "
    "never a generic stock-photo look. no text, no letters, no typography, no logos, no watermark, "
    "no signage, and no brand names. Keep the upper third uncluttered with clear "
    "headroom for advertising copy. Do not imitate a real brand or include legible writing."
)


def frame_image_prompt(prompt: str, style: ImageStyle) -> str:
    """Apply the selected visual style and the non-optional text-free image frame."""
    return f"{prompt.strip()}. {IMAGE_STYLE_PROMPTS[style]}. {_IMAGE_FRAME}"
