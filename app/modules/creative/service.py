"""Creative Studio: briefs, a queue with one worker, review, test figures and the next batch.

One creative after the other: the local model and the video encoder both need the whole computer. The queue is the
database, so work that was interrupted continues at the next start.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from random import Random
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.ai.base import AIProvider
from app.ai.errors import AIUnavailableError
from app.core.config_loader import config_for_settings
from app.core.errors import ConflictError, GrowthOSError, InvalidRequestError, NotFoundError
from app.db.base import utc_now
from app.db.models import Campaign, CreativeAsset, CreativeBrief
from app.db.models.enums import CreativeAssetStatus, CreativeBriefStatus
from app.modules.creative import figures
from app.modules.creative.config import CreativeConfig, load_creative_config
from app.modules.creative.claims import claim_problems
from app.modules.creative.copy import Copy, prepared_copy, write_copy
from app.modules.creative.render import render
from app.modules.creative.results import winning_angles
from app.settings import Settings

QUEUED, COPY, RENDER, DONE, FAILED = "queued", "copy", "render", "done", "failed"
WORKING = (COPY, RENDER)
PASSED, REJECTED = "passed", "rejected"
MAX_BATCH = 30
CHANNEL = "meta_linkedin"
STOPPED = "Stopped before it was produced"
log = logging.getLogger("app.creative")

ModelSource = Callable[[float, int], Callable[[], AIProvider] | None]
Renderer = Callable[..., tuple[list[dict[str, Any]], list[dict[str, Any]]]]


@dataclass(frozen=True)
class Choice:
    persona: str
    angle: str
    hook: str
    format: str


def plan_batch(count: int, config: CreativeConfig, personas: Sequence[str], start: int = 0, winners: Sequence[str] = ()) -> list[Choice]:
    """Different combinations with every format, hook and persona about equally often.

    With winners, every second creative uses one of their angles, in turn, each time with another hook and format."""
    angles, hooks, formats = ([e.key for e in entries] for entries in (config.angles, config.hooks, config.formats))
    others = [key for key in angles if key not in winners] or angles
    choices = []
    for number in range(start, start + count):
        if winners and number % 2 == 0:
            turn, angle = divmod(number // 2, len(winners))
            angle = winners[angle]
        elif winners:
            turn, angle = divmod(number // 2, len(others))
            angle = others[angle]
        else:
            turn, angle = divmod(number, len(angles))
            angle = angles[angle]
        step = number + turn
        # An angle which comes round again is told in another format. Shifted once per round of formats, so that no hook
        # is tied to one format when their numbers are equal.
        position = angles.index(angle)
        format_ = formats[(position + position // len(formats) - turn) % len(formats)]
        # The personas the angle is written for, in turn. An angle without a match takes them all in turn.
        fitting = [key for key in config.angle(angle).personas if key in personas]
        persona = fitting[turn % len(fitting)] if fitting else personas[step % len(personas)]
        choices.append(Choice(persona, angle, hooks[step % len(hooks)], format_))
    return choices


class CreativeService:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings, model: ModelSource,
                 busy: Callable[[], bool] = lambda: False, renderer: Renderer = render) -> None:
        """`model` gives a way to reach the local model or None. While `busy` says yes, the queue waits."""
        self._sessions, self._settings, self._model, self._busy, self._renderer = sessions, settings, model, busy, renderer
        self._lock, self._closing = threading.RLock(), threading.Event()
        self._worker: threading.Thread | None = None

    # ------------------------------------------------------------- life cycle
    def recover(self) -> None:
        """What was in work when the application stopped starts again."""
        with self._sessions() as session:
            session.execute(update(CreativeAsset).where(CreativeAsset.render_state.in_(WORKING)).values(render_state=QUEUED, progress=0))
            session.commit()
            waiting = session.scalar(select(func.count()).where(CreativeAsset.render_state == QUEUED))
        if waiting:
            self._wake()

    def close(self) -> None:
        self._closing.set()
        if self._worker:
            self._worker.join(timeout=5)

    def _wake(self) -> None:
        with self._lock:
            if not self._closing.is_set() and (self._worker is None or not self._worker.is_alive()):
                self._worker = threading.Thread(target=self._run, name="creative-worker", daemon=True)
                self._worker.start()

    def wait(self, seconds: float) -> bool:
        """For scripts and tests: True as soon as nothing is left to produce."""
        worker = self._worker
        if worker:
            worker.join(timeout=seconds)
        return worker is None or not worker.is_alive()

    # ---------------------------------------------------------------- folders
    def folder(self, asset_id: int) -> Path:
        return self._settings.resolved_creatives_dir / str(asset_id)

    def file(self, session: Session, asset_id: int, name: str) -> Path:
        """Only files that production has recorded for this creative."""
        asset = self.get(session, asset_id)
        if name not in {f["name"] for f in asset.files or []} or not (path := self.folder(asset_id) / name).is_file():
            raise NotFoundError("This file does not exist")
        return path

    # ----------------------------------------------------------------- orders
    def create(self, session: Session, campaign: Campaign, choices: Sequence[Choice], language: str, batch: str | None = None) -> list[CreativeAsset]:
        config = load_creative_config(self._settings, language)
        personas = config_for_settings(self._settings).personas
        assets = []
        for choice in choices:
            angle, hook, format_ = config.angle(choice.angle), config.hook(choice.hook), config.format(choice.format)
            if choice.persona not in personas.keys():
                raise InvalidRequestError(f"Unknown persona '{choice.persona}'")
            persona = personas.get_persona(choice.persona)
            brief = CreativeBrief(
                campaign_id=campaign.id, channel=CHANNEL, objective="Enquiries from companies", audience=persona.title_en,
                key_message=angle.headlines[hook.key], language=language, status=CreativeBriefStatus.READY,
                persona_key=choice.persona, angle_key=angle.key, hook_key=hook.key, format_key=format_.key, batch_key=batch)
            asset = CreativeAsset(brief=brief, asset_type=format_.outputs[0].kind, format=format_.key, render_state=QUEUED, progress=0,
                                  status=CreativeAssetStatus.DRAFT)
            session.add(asset)
            assets.append(asset)
        session.commit()
        self._wake()
        return assets

    def create_batch(self, session: Session, campaign: Campaign, count: int, language: str, use_winners: bool = False,
                     start: int | None = None) -> str:
        """`start`: position in the rotation of combinations. By default the batch continues after the earlier creatives."""
        with self._lock:
            return self._create_batch(session, campaign, count, language, use_winners, start)

    def _create_batch(self, session: Session, campaign: Campaign, count: int, language: str, use_winners: bool, start: int | None) -> str:
        if not 1 <= count <= MAX_BATCH:
            raise InvalidRequestError(f"A batch has 1 to {MAX_BATCH} creatives")
        if self.open_work(session):
            raise ConflictError("Creatives are still being produced. Wait for them or stop them first")
        config = load_creative_config(self._settings, language)
        own = select(CreativeBrief).where(CreativeBrief.campaign_id == campaign.id)
        before = session.scalar(select(func.count()).select_from(own.subquery())) or 0
        winners: list[str] = []
        if use_winners and not (winners := winning_angles(self.assets(session, campaign.id), config.winner.min_impressions)):
            raise InvalidRequestError("There is no result with enough impressions yet. Enter test figures first")
        known = {a.key for a in config.angles}
        personas = config_for_settings(self._settings).personas.keys()
        key = f"{utc_now():%Y%m%d-%H%M%S-%f}"
        self.create(session, campaign, plan_batch(count, config, list(personas), before if start is None else start, [w for w in winners if w in known]), language, key)
        return key

    def variations(self, session: Session, campaign: Campaign, asset_id: int) -> str:
        """The idea of one creative (persona, angle, hook, language) in every other format, as its own batch."""
        with self._lock:
            brief = self.get(session, asset_id).brief
            if self.open_work(session):
                raise ConflictError("Creatives are still being produced. Wait for them or stop them first")
            config = load_creative_config(self._settings, brief.language)
            choices = [Choice(brief.persona_key, brief.angle_key, brief.hook_key, f.key) for f in config.formats if f.key != brief.format_key]
            key = f"{utc_now():%Y%m%d-%H%M%S-%f}"
            self.create(session, campaign, choices, brief.language, key)
            return key

    def open_work(self, session: Session) -> int:
        return session.scalar(select(func.count()).where(CreativeAsset.render_state.in_((QUEUED, *WORKING)))) or 0

    def stop(self, session: Session, campaign_id: int) -> int:
        """Remove this campaign's waiting work. The claimed creative finishes."""
        briefs = select(CreativeBrief.id).where(CreativeBrief.campaign_id == campaign_id)
        result = session.execute(update(CreativeAsset).where(
            CreativeAsset.render_state == QUEUED, CreativeAsset.brief_id.in_(briefs)
        ).values(render_state=FAILED, error=STOPPED))
        session.commit()
        return result.rowcount

    def retry(self, session: Session, asset_id: int) -> None:
        self.get(session, asset_id)
        result = session.execute(update(CreativeAsset).where(
            CreativeAsset.id == asset_id, CreativeAsset.render_state == FAILED
        ).values(render_state=QUEUED, error=None, progress=0))
        if not result.rowcount:
            raise ConflictError("Only a failed creative can be produced again")
        session.commit()
        self._wake()

    # ------------------------------------------------------------------- read
    def get(self, session: Session, asset_id: int) -> CreativeAsset:
        asset = session.get(CreativeAsset, asset_id)
        if asset is None:
            raise NotFoundError(f"Creative {asset_id} was not found")
        return asset

    def assets(self, session: Session, campaign_id: int) -> list[CreativeAsset]:
        """Newest batch first, inside a batch in the order of production."""
        rows = session.scalars(
            select(CreativeAsset).join(CreativeAsset.brief).options(joinedload(CreativeAsset.brief))
            .where(CreativeBrief.campaign_id == campaign_id, CreativeAsset.render_state.is_not(None)).order_by(CreativeAsset.id)).all()
        return sorted(rows, key=lambda a: a.brief.batch_key or f"{a.created_at:%Y%m%d-%H%M%S}", reverse=True)

    # ----------------------------------------------------------------- review
    def decide(self, session: Session, asset_id: int, approved: bool) -> None:
        asset = self.get(session, asset_id)
        if asset.render_state != DONE:
            raise ConflictError("This creative is not finished")
        if approved and asset.check_status != PASSED:
            raise ConflictError("This creative did not pass every check, so it cannot be approved")
        asset.status = CreativeAssetStatus.APPROVED if approved else CreativeAssetStatus.REJECTED
        session.commit()

    def enter_figures(self, session: Session, asset_id: int, impressions: int, clicks: int, leads: int, simulated: bool,
                      spend: float | None = None, qualified_leads: int | None = None) -> None:
        asset = self.get(session, asset_id)
        if asset.render_state != DONE:
            raise ConflictError("This creative is not finished")
        if not 0 <= leads <= clicks <= impressions:
            raise InvalidRequestError("Leads cannot exceed clicks, and clicks cannot exceed impressions")
        if qualified_leads is not None and not 0 <= qualified_leads <= leads:
            raise InvalidRequestError("Qualified leads cannot exceed leads")
        if spend is not None and not spend >= 0:
            raise InvalidRequestError("Spend cannot be negative")
        asset.impressions, asset.clicks, asset.leads, asset.figures_simulated = impressions, clicks, leads, simulated
        figures.write(session, [asset], {asset.id: {"spend": spend, "qualified_leads": qualified_leads}})
        session.commit()

    def choose_winner(self, session: Session, campaign_id: int, asset_id: int, chosen: bool) -> None:
        """The person's choice, one per campaign. It stands beside the statistical hint and does not change it."""
        asset = self.get(session, asset_id)
        if asset.render_state != DONE or not asset.impressions:
            raise ConflictError("A winner needs a finished creative with test figures")
        assets = self.assets(session, campaign_id)
        marks = figures.extras(session, assets)
        changes = {number: {"winner": False} for number, extra in marks.items() if extra.winner}
        changes[asset.id] = {"winner": chosen}
        figures.write(session, assets, changes)
        session.commit()

    def sample_figures(self, session: Session, campaign_id: int) -> int:
        """Invented results for the demonstration. They are marked, and figures a person entered are never replaced."""
        changed, assets, extra = 0, self.assets(session, campaign_id), {}
        for asset in assets:
            if asset.render_state != DONE or (asset.impressions is not None and not asset.figures_simulated):
                continue
            chance = Random(f"{asset.brief.angle_key}-{asset.id}")  # the same figures at every click
            strength = Random(asset.brief.angle_key or "").uniform(0.004, 0.016)
            asset.impressions = chance.randrange(1800, 5200, 10)
            asset.clicks = round(asset.impressions * strength * chance.uniform(0.75, 1.25))
            asset.leads = sum(chance.random() < 0.05 for _ in range(asset.clicks))
            asset.figures_simulated = True
            extra[asset.id] = {"spend": round(asset.impressions * chance.uniform(0.006, 0.012), 2),
                               "qualified_leads": sum(chance.random() < 0.4 for _ in range(asset.leads))}
            changed += 1
        figures.write(session, assets, extra)
        session.commit()
        return changed

    # ------------------------------------------------------------- production
    def _run(self) -> None:
        while not self._closing.is_set():
            if self._busy():
                self._closing.wait(2)
                continue
            with self._lock, self._sessions() as session:
                asset_id = session.scalar(select(CreativeAsset.id).where(CreativeAsset.render_state == QUEUED).order_by(CreativeAsset.id).limit(1))
                if asset_id is None:
                    self._worker = None  # under the lock: whoever adds work after this starts a new worker
                    return
                claimed = session.execute(update(CreativeAsset).where(
                    CreativeAsset.id == asset_id, CreativeAsset.render_state == QUEUED
                ).values(render_state=COPY, progress=0))
                session.commit()
                if not claimed.rowcount:
                    continue
            try:
                self._produce(asset_id)
            except Exception as exc:  # noqa: BLE001 - one creative must not end the queue
                log.exception("Creative %s failed", asset_id)
                self._set(asset_id, render_state=FAILED, error=(exc.message if isinstance(exc, GrowthOSError) else f"Unexpected error: {exc}")[:500])

    def _set(self, asset_id: int, **values: Any) -> None:
        with self._sessions() as session:
            session.execute(update(CreativeAsset).where(CreativeAsset.id == asset_id).values(**values))
            session.commit()

    def _headlines(self, session: Session, brief: CreativeBrief) -> set[str]:
        """Headlines of the same campaign and language. Two creatives with the same one would be one test, not two."""
        texts = session.scalars(select(CreativeAsset.content_text).join(CreativeAsset.brief).where(
            CreativeBrief.campaign_id == brief.campaign_id, CreativeBrief.language == brief.language,
            CreativeAsset.content_text.is_not(None), CreativeBrief.id != brief.id,
            CreativeBrief.batch_key == brief.batch_key))
        return {headline(text).casefold() for text in texts}

    def _produce(self, asset_id: int) -> None:
        self._set(asset_id, render_state=COPY, progress=0, error=None)
        with self._sessions() as session:
            brief = self.get(session, asset_id).brief
            config = load_creative_config(self._settings, brief.language)
            angle, hook, format_ = config.angle(brief.angle_key or ""), config.hook(brief.hook_key or ""), config.format(brief.format_key or "")
            persona = config_for_settings(self._settings).personas.get_persona(brief.persona_key or "")
            taken = self._headlines(session, brief)

        def unavailable() -> AIProvider:
            raise AIUnavailableError("it is not running or is needed by a research job")

        copy = write_copy(angle, hook, persona, config, self._model(config.model_timeout_seconds, config.model_retries) or unavailable, taken)
        folder, shown = self.folder(asset_id), -1

        def progress(percent: int) -> None:
            nonlocal shown
            if percent != shown:
                shown = percent
                self._set(asset_id, progress=percent)

        for attempt in (copy, prepared_copy(angle, hook, persona.key, config, "The text of the model did not fit the layout")):
            self._set(asset_id, render_state=RENDER, progress=0, content_text=json.dumps(attempt.as_dict(), ensure_ascii=False))
            files, checks = self._renderer(attempt, angle, format_, config, folder, progress, hook.first)
            unique = attempt.headline.casefold() not in taken
            checks.append({"name": "Headline", "ok": unique, "detail": "No other creative uses this headline" if unique else "Another creative uses the same headline"})
            problems = [problem for text in (attempt.headline, attempt.subline, attempt.primary_text, attempt.ad_headline,
                        *(f"{fact.title}. {fact.text}" for fact in attempt.facts),
                        *(line.text for line in angle.chat if format_.template == "chat_story"),
                        *(angle.story if format_.template in ("carousel", "short_video") else ())) for problem in claim_problems(text, config)]
            checks.append({"name": "Offer facts", "ok": not problems,
                           "detail": "; ".join(problems) if problems else "Every statement passed the offer claim rules"})
            passed = all(c["ok"] for c in checks)
            if passed or attempt.source == "prepared":
                break
        self._set(asset_id, render_state=DONE, progress=100, files=files, file_path=str(folder), check_report=checks,
                  check_status=PASSED if passed else REJECTED, copy_source=attempt.source, copy_note=attempt.note or None,
                  status=CreativeAssetStatus.IN_REVIEW)


def headline(content: str | None) -> str:
    return texts_of(content).get("headline", "")


def texts_of(content: str | None) -> dict[str, Any]:
    try:
        value = json.loads(content or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


__all__ = ["Choice", "Copy", "CreativeService", "headline", "plan_batch", "texts_of"]
