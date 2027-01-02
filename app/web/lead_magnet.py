"""The page Lead Magnet, and the calculator itself: one German page that needs nothing from this application but its files."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings_dep
from app.api.origin import require_own_origin
from app.modules.lead_magnet.config import load_calculator_config, page_values
from app.modules.lead_magnet.service import recent_leads
from app.settings import Settings
from app.web.routes import WEB_DIR, render, templates

router = APIRouter(include_in_schema=False, dependencies=[Depends(require_own_origin)])
AppSettings = Annotated[Settings, Depends(get_settings_dep)]
FILES = ("css/calculator.css", "js/calculator.js", "js/calculator-page.js")


def calculator_html(settings: Settings, *, submit_url: str, preview: bool, font_base: str, privacy_url: str = "", consent_extra: dict[str, str] | None = None, demo: bool = False,
                    notice: tuple[str, str] | None = None, language: str = "") -> str:
    """The whole page as one file: styles and scripts are inside, so that it can be put on any web server."""
    css, *scripts = ((WEB_DIR / "static" / name).read_text(encoding="utf-8") for name in FILES)
    values: dict[str, Any] = page_values(settings) | {"submit_url": submit_url, "preview": preview} | {"demo": demo} | ({"lang": language} if language else {})
    return templates.env.get_template("calculator.html").render(
        v=values, cfg=load_calculator_config(settings), css=css.replace("{fonts}", font_base), scripts=scripts, preview=preview,
        privacy_url=privacy_url, consent_extra=consent_extra, demo=demo, notice=notice)


def privacy_html(controller: dict[str, Any], *, font_base: str) -> str:
    """Legal notice and privacy notice. `controller` holds the values of config/calculator_public.yaml."""
    css = (WEB_DIR / "static" / "css" / "calculator.css").read_text(encoding="utf-8").replace("{fonts}", font_base)
    return templates.env.get_template("calculator_privacy.html").render(c=controller, css=css)


templates.env.filters["day"] = lambda value: f"{value:%d.%m.%Y}" if isinstance(value, date) else ""


@router.get("/lead-magnet", response_class=HTMLResponse)
def lead_magnet_page(request: Request, session: Annotated[Session, Depends(get_db)], settings: AppSettings) -> HTMLResponse:
    cfg = load_calculator_config(settings)
    sync = getattr(request.app.state, "calculator_sync", None)
    return render(request, settings, "lead_magnet.html", "lead-magnet", "Lead Magnet", leads=recent_leads(session), cfg=cfg,
                  sync=sync if sync and sync.configured else None, public_url=settings.calculator_sync_url)


@router.get("/lead-magnet/calculator", response_class=HTMLResponse)
def calculator_preview(settings: AppSettings) -> HTMLResponse:
    html = calculator_html(settings, submit_url="/api/v1/calculator/enquiries", preview=True, font_base="/static/fonts")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})
