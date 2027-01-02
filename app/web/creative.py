"""The pages of the Creative Studio: orders, gallery, test results and one creative."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.deps import get_config_dep, get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.core.config_loader import AppConfig
from app.core.errors import NotFoundError
from app.db.models import CreativeAsset
from app.db.models.enums import CreativeAssetStatus
from app.modules.creative import figures
from app.modules.creative.config import CreativeConfig, load_creative_config
from app.modules.creative.figures import NONE, Extra
from app.modules.creative.results import click_rate, cost_per, measured, rank_by, rank_creatives
from app.modules.creative.service import DONE, FAILED, MAX_BATCH, PASSED, QUEUED, WORKING, texts_of
from app.settings import Settings
from app.web.context import resolve_campaign
from app.web.routes import render

router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
Db = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings_dep)]
Config = Annotated[AppConfig, Depends(get_config_dep)]
STATES = {QUEUED: "Waiting", "copy": "Writing the text", "render": "Rendering", DONE: "Finished", FAILED: "Failed"}
DECISIONS = {CreativeAssetStatus.IN_REVIEW: "Open", CreativeAssetStatus.APPROVED: "Approved", CreativeAssetStatus.REJECTED: "Rejected"}
SHOW = {"": "Ready to use", "all": "All", "open": "To review", "approved": "Approved", "rejected": "Rejected", "failed": "Failed"}
TEST_FIELDS = (("angle_key", "Angle"), ("hook_key", "Hook"), ("format_key", "Format"), ("persona_key", "Persona"))


def _labels(config: CreativeConfig, app_config: AppConfig) -> dict[str, dict[str, str]]:
    return {
        "angle_key": {a.key: a.label for a in config.angles}, "hook_key": {h.key: h.label for h in config.hooks},
        "format_key": {f.key: f.label for f in config.formats}, "persona_key": {p.key: p.title_en for p in app_config.personas.personas},
    }


def _entry(asset: CreativeAsset, labels: dict[str, dict[str, str]]) -> dict[str, Any]:
    files, text, brief = asset.files or [], texts_of(asset.content_text), asset.brief
    pictures = [f for f in files if f["name"].endswith((".png", ".jpg"))]
    return {
        "id": asset.id, "state": asset.render_state, "state_label": STATES.get(asset.render_state or "", ""), "progress": asset.progress or 0,
        "error": asset.error, "text": text, "headline": text.get("headline") or brief.key_message, "language": brief.language,
        "cover": pictures[0] if pictures else None, "files": files, "batch": brief.batch_key, "version": int(asset.updated_at.timestamp()),
        "decision": DECISIONS.get(asset.status, ""), "status": asset.status.value, "passed": asset.check_status == PASSED,
        "checks": asset.check_report or [], "copy_source": asset.copy_source, "copy_note": asset.copy_note,
        "impressions": asset.impressions, "clicks": asset.clicks, "leads": asset.leads, "figures_simulated": asset.figures_simulated,
        **{field.removesuffix("_key"): labels[field].get(getattr(brief, field) or "", getattr(brief, field) or "") for field in labels},
    }


def _shown(asset: CreativeAsset, show: str) -> bool:
    if show == "failed":
        return asset.render_state == FAILED or asset.check_status == "rejected"
    if not show:  # what can be handed over: rejected and failed work is one click away
        return asset.status is not CreativeAssetStatus.REJECTED and asset.render_state != FAILED and asset.check_status != "rejected"
    wanted = {"open": CreativeAssetStatus.IN_REVIEW, "approved": CreativeAssetStatus.APPROVED, "rejected": CreativeAssetStatus.REJECTED}.get(show)
    return wanted is None or asset.status is wanted


def _test(asset: CreativeAsset, extra: Extra) -> dict[str, Any]:
    """The figures of one creative test with the rates calculated from them."""
    return {"spend": extra.spend, "qualified_leads": extra.qualified_leads, "winner": extra.winner,
            "click_rate": click_rate(asset.clicks, asset.impressions), "cost_per_lead": cost_per(extra.spend, asset.leads),
            "cost_per_qualified": cost_per(extra.spend, extra.qualified_leads)}


def _comparison(chosen: Sequence[CreativeAsset], marks: dict[int, Extra], least: int, labels: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Selected creatives side by side, one row each: nothing is added up, so simulated and genuine figures stay apart.

    The hint is about the click rate only, and counts genuine figures alone as soon as there are any."""
    standings = rank_creatives(chosen, least)
    hint = standings[0] if len(standings) > 1 else None
    return {
        "rows": [{**_entry(a, labels), **_test(a, marks.get(a.id, NONE))} for a in chosen],
        "hint": int(hint.key) if hint else None, "certain": bool(hint and hint.clear), "min_impressions": least,
        "mixed": len({a.figures_simulated for a in chosen}) > 1,
    }


def _results(assets: Sequence[CreativeAsset], config: CreativeConfig, labels: dict[str, dict[str, str]]) -> dict[str, Any] | None:
    rows = measured(assets)
    if not rows:
        return None
    least = config.winner.min_impressions
    by_id = {str(a.id): a for a in rows}
    return {
        "sample": all(a.figures_simulated for a in rows), "min_impressions": least, "count": len(rows),
        "creatives": [{"rate": s.rate, "certain": s.clear, **_entry(by_id[s.key], labels)} for s in rank_creatives(assets, least)[:3]],
        "groups": [{"label": label, "rows": [{"label": labels[field].get(s.key, s.key), "rate": s.rate, "certain": s.clear}
                                             for s in rank_by(assets, field, least)[:5]]} for field, label in TEST_FIELDS],
    }


@router.get("/creative", response_class=HTMLResponse)
def creative_page(request: Request, session: Db, settings: AppSettings, app_config: Config,
                  batch: str = "", format: str = "", show: str = "",
                  source: Annotated[int, Query(alias="from", ge=0)] = 0, hooks: bool = False,
                  compare: Annotated[list[int] | None, Query(max_length=MAX_BATCH)] = None) -> HTMLResponse:
    campaign, service = resolve_campaign(request, session), request.app.state.creative
    config = load_creative_config(settings)
    labels = _labels(config, app_config)
    everything = service.assets(session, campaign.id) if campaign else []
    batches = list(dict.fromkeys(a.brief.batch_key for a in everything if a.brief.batch_key))
    sizes = Counter(a.brief.batch_key for a in everything)
    batch, format = batch if batch in batches else "", format if format in labels["format_key"] else ""
    show = show if show in SHOW else ""
    listed = [a for a in everything if (not batch or a.brief.batch_key == batch) and (not format or a.brief.format_key == format) and _shown(a, show)]
    states = Counter(a.render_state for a in everything)
    open_work = [a for a in everything if a.render_state in (QUEUED, *WORKING)]
    # The batch in work, for the progress bar: everything of it counts, not only what is left.
    group = [a for a in everything if open_work and a.brief.batch_key == open_work[0].brief.batch_key] if open_work else []
    now = next((a for a in open_work if a.render_state in WORKING), None)
    chosen = next((a.brief for a in everything if a.id == source), None)
    seed = {"persona": chosen.persona_key, "angle": chosen.angle_key, "hook": chosen.hook_key, "language": chosen.language, "others": hooks} if chosen else {}
    marks = figures.extras(session, everything)
    comparable = [a for a in everything if a.render_state == DONE and a.impressions]
    picked = [a for a in comparable if a.id in set(compare or ())]
    winner = next((a for a in comparable if marks.get(a.id, NONE).winner), None)
    return render(
        request, settings, "creative.html", "creative", "Creative Studio", config=config, labels=labels, max_batch=MAX_BATCH,
        cities=app_config.cities.cities, default_city=app_config.cities.default_city,
        items=[_entry(a, labels) for a in listed], total=len(everything), batches=[(b, sizes[b]) for b in batches], shows=SHOW,
        batch=batch, format_key=format, show=show, content_language=campaign.content_language if campaign else "de",
        work={"left": len(open_work), "done": sum(a.render_state == DONE for a in group), "all": len(group), "now": _entry(now, labels) if now else None}
        if open_work else None,
        finished=states[DONE], ready=sum(_shown(a, "") for a in everything), rejected=sum(_shown(a, "rejected") for a in everything), results=_results(everything, config, labels),
        comparable={a.id for a in comparable}, picked={a.id for a in picked}, asked_to_compare=compare is not None,
        comparison=_comparison(picked, marks, config.winner.min_impressions, labels) if len(picked) > 1 else None,
        winner={**_entry(winner, labels), **_test(winner, marks[winner.id])} if winner else None,
        export_batch=batch or (batches[0] if batches else ""), seed=seed,
    )


@router.get("/creative/{asset_id}", response_class=HTMLResponse)
def creative_detail(asset_id: int, request: Request, session: Db, settings: AppSettings, app_config: Config) -> HTMLResponse:
    campaign, service = resolve_campaign(request, session), request.app.state.creative
    asset = service.get(session, asset_id)
    if campaign is None or asset.brief.campaign_id != campaign.id:
        raise NotFoundError(f"Creative {asset_id} was not found")
    config = load_creative_config(settings, asset.brief.language if asset.brief.language in ("de", "en") else "de")
    order = [a.id for a in service.assets(session, campaign.id)]
    at = order.index(asset.id) if asset.id in order else -1
    return render(
        request, settings, "creative_detail.html", "creative", "Creative Studio", config=config,
        c={**_entry(asset, _labels(config, app_config)), **_test(asset, figures.extras(session, [asset]).get(asset.id, NONE))},
        angle=next((a for a in config.angles if a.key == asset.brief.angle_key), None),
        previous_id=order[at - 1] if at > 0 else None, next_id=order[at + 1] if 0 <= at < len(order) - 1 else None,
    )
