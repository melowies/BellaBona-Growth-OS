from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__, i18n
from app.api.routes import acceptance as acceptance_routes
from app.api.routes import campaigns as campaigns_routes
from app.api.routes import companies as companies_routes
from app.api.routes import core as core_routes
from app.api.routes import creative as creative_routes
from app.api.routes import discovery as discovery_routes
from app.api.routes import crm as crm_routes
from app.api.routes import lead_magnet as lead_magnet_routes
from app.api.routes import outreach as outreach_routes
from app.api.routes import research as research_routes
from app.api.routes import voice as voice_routes
from app.core import logging as app_logging
from app.core.config_loader import config_for_settings
from app.discovery.config import load_discovery_config
from app.discovery.runner import DiscoveryManager
from app.core.errors import GrowthOSError
from app.db.bootstrap import seed_default_campaign
from app.db.migrations import run_migrations
from app.db.session import create_engine_from_settings, create_session_factory
from app.modules.lead_magnet.sync import CalculatorSync
from app.modules.creative.service import CreativeService
from app.modules.outreach.service import OutreachService
from app.modules.voice.service import VoiceService
from app.research.service import ResearchService
from app.settings import Settings, get_settings
from app.web import analytics as web_analytics
from app.web import creative as web_creative
from app.web import creative_live as web_creative_live
from app.web import live as web_live
from app.web import crm as web_crm
from app.web import lead_magnet as web_lead_magnet
from app.web import outreach as web_outreach
from app.web import research as web_research
from app.web import routes as web_routes
from app.web import voice as web_voice

API_PREFIX = "/api/v1"

_HTTP_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    app_logging.configure_logging(app_settings)
    logger = app_logging.get_logger("app.main")
    engine = create_engine_from_settings(app_settings)
    session_factory = create_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logger.info(
            "Starting Bella&Bona Growth OS v%s env=%s simulation_mode=%s database_url=%s",
            __version__,
            app_settings.app_env,
            app_settings.simulation_mode,
            app_settings.safe_database_url(),
        )
        run_migrations(engine)
        with session_factory() as session:
            seed_default_campaign(session, config_for_settings(app_settings))
        orphaned = app.state.discovery.mark_orphans()
        if orphaned:
            logger.warning("Marked %d interrupted discovery run(s)", orphaned)
        app.state.research.recover()
        app.state.voice.recover()
        app.state.creative.recover()
        app.state.calculator_sync.start()
        yield
        app.state.calculator_sync.close()
        app.state.creative.close()
        app.state.research.close()
        app.state.outreach.close()
        engine.dispose()
        logger.info("Shutting down Bella&Bona Growth OS")

    app = FastAPI(
        title="Bella&Bona Growth OS",
        version=__version__,
        description="Evidence-first growth operating system for Bella&Bona (Phase 1 foundation).",
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.discovery = DiscoveryManager(
        session_factory, app_settings, config_for_settings(app_settings), load_discovery_config(app_settings)
    )
    app.state.research = ResearchService(session_factory, app_settings, discovery=app.state.discovery)
    app.state.outreach = OutreachService(session_factory, app_settings, app.state.research)
    app.state.voice = VoiceService(session_factory, app_settings, app.state.research)
    app.state.calculator_sync = CalculatorSync(session_factory, app_settings)
    app.state.creative = CreativeService(session_factory, app_settings, app.state.research.spare_model, busy=app.state.voice.in_call)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = request.headers.get(app_logging.REQUEST_ID_HEADER) or uuid.uuid4().hex
        token = app_logging.request_id_var.set(request_id)
        i18n.set_language(request.cookies.get(i18n.COOKIE))
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Unhandled error for %s %s", request.method, request.url.path)
            app_logging.request_id_var.reset(token)
            raise
        duration_ms = (time.perf_counter() - started) * 1000.0
        response.headers[app_logging.REQUEST_ID_HEADER] = request_id
        logger.info(
            "%s %s -> %s (%.1f ms)",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
        )
        app_logging.request_id_var.reset(token)
        return response

    def _is_api(request: Request) -> bool:
        return request.url.path.startswith(API_PREFIX)

    def _error_page(request: Request, status_code: int, title: str, message: str) -> HTMLResponse:
        response = web_routes.render(
            request,
            app_settings,
            "error.html",
            "",
            title,
            status_code=status_code,
            error_title=i18n._(title),
            message=i18n._(message),
        )
        response.status_code = status_code
        return response

    @app.exception_handler(GrowthOSError)
    async def growth_os_error_handler(request: Request, exc: GrowthOSError):
        status = exc.http_status or 500
        if not _is_api(request):
            return _error_page(request, status, "Error" if status >= 500 else "Not found" if status == 404 else "Request error", exc.message)
        return JSONResponse(status_code=status, content={"detail": i18n._(exc.message), "code": exc.code})

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        if not _is_api(request) and not request.url.path.startswith(("/static", "/openapi", "/docs", "/redoc")):
            title = "Page not found" if exc.status_code == 404 else "Request error"
            message = "That page does not exist." if exc.status_code == 404 else str(exc.detail)
            return _error_page(request, exc.status_code, title, message)
        code = _HTTP_ERROR_CODES.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": i18n._(exc.detail), "code": code},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        if not _is_api(request):
            return _error_page(request, 422, "Invalid request", "The request parameters were not valid.")
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(exc.errors()), "code": "validation_error"},
        )

    app.mount("/static", StaticFiles(directory=str(web_routes.WEB_DIR / "static")), name="static")

    api_router = APIRouter(prefix=API_PREFIX)
    api_router.include_router(core_routes.router)
    api_router.include_router(campaigns_routes.router)
    api_router.include_router(companies_routes.router)
    api_router.include_router(discovery_routes.router)
    api_router.include_router(research_routes.router)
    api_router.include_router(acceptance_routes.router)
    api_router.include_router(crm_routes.router)
    api_router.include_router(outreach_routes.router)
    api_router.include_router(voice_routes.router)
    api_router.include_router(lead_magnet_routes.router)
    api_router.include_router(creative_routes.router)
    app.include_router(api_router)
    app.include_router(web_research.router)
    app.include_router(web_crm.router)
    app.include_router(web_outreach.router)
    app.include_router(web_voice.router)
    app.include_router(web_lead_magnet.router)
    app.include_router(web_creative.router)
    app.include_router(web_creative_live.router)
    app.include_router(web_live.router)
    app.include_router(web_live.search_router)
    app.include_router(web_analytics.router)
    app.include_router(web_routes.router)
    return app


def __getattr__(name: str) -> FastAPI:
    """`app.main:app`, built when it is first asked for: importing `create_app` (the public demo, the tests) opens nothing."""
    if name != "app":
        raise AttributeError(name)
    globals()["app"] = create_app()
    return globals()["app"]
