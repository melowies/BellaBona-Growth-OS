"""Drafts from the city research of the public demo: templates only, no model, nothing kept. No fact was accepted by a
person, so every fact used is marked as not confirmed, and nobody is addressed by name."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import SimpleNamespace
from typing import Any

from app.core.config_loader import AppConfig
from app.modules.outreach.config import load_outreach_configs, offer_values
from app.modules.outreach.facts import CONTACT, proposable, short_name
from app.modules.outreach.writer import write
from app.settings import Settings


def public_drafts(
    *, name: str, website: str, city: str, found: Iterable[Mapping], app_config: AppConfig, settings: Settings, language: str,
) -> dict[str, Any]:
    configs = load_outreach_configs(settings)
    config = configs.get(language) or configs["de"]
    company = SimpleNamespace(city=city, website=website)
    facts = [f for f in proposable(company, config, found) if f.kind != CONTACT and "[name hidden]" not in f"{f.words} {f.quotation}"]
    offer = offer_values(app_config.offer, config.words)
    personas = []
    for persona in app_config.personas.personas:
        if persona.key not in config.personas:
            continue
        title = getattr(persona, f"title_{config.language}", persona.title_en)
        drafts, _problem = write(facts, company=short_name(name), city=city, persona_key=persona.key, persona_words=title, config=config, offer=offer, provider=None)
        used = {i for d in drafts for s in d.sentences for i in s["facts"]}
        personas.append({
            "key": persona.key, "label": title,
            "facts": [{"quotation": f.quotation, "url": f.url} for f in facts if f.id in used],
            "messages": [{"channel": config.channels[d.channel].label, "step": d.step.label, "day": d.step.day, "subject": d.subject, "body": d.body} for d in drafts],
        })
    return {"language": config.language, "suggested": config.default_persona, "personas": personas}
