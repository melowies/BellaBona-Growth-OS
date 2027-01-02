"""The public demo: `python -m app.demo.server`.

A gateway in front of the unchanged application. It refuses everything that is not listed in `policy`, gives every
visitor who changes something a database copy of their own, and keeps the changed rows in the store. Visitors who only
read share one copy. The local application (`python -m app`) does not use any of this.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import html
import json
import logging
import os
import pickle
import re
import secrets
import shutil
import tempfile
import time
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from app import i18n
from app.db.base import utc_now
from app.demo import migrate, policy, state, voices
from app.demo.store import D1Store, FileStore, Store, StoreError, StoreFull
from app.main import create_app
from app.settings import PROJECT_ROOT, Settings
from app.web.context import CAMPAIGN_COOKIE

log = logging.getLogger("app.demo")

COOKIE = "bb_demo"
PORT = int(os.environ.get("PORT") or 3001)
INNER_HOST = "127.0.0.1"
MAX_BODY = 64 * 1024
# One path carries the whole map answer of a large town from the visitor's browser: 800 places at most.
LARGER_BODIES = {"/discovery-live-rank": 256 * 1024}
MAX_APPS = int(os.environ.get("DEMO_MAX_APPS") or 4)
MAX_KEPT_PAGES = 120
MAX_SHARED_RENDERS = 3  # per process, leave room for nested reads
SHARED_WAIT_SECONDS = 6.0  # queue wait only, never cancel an active DB operation
# Pages that bring every score to today before they answer. One that is missing here still works, but holds its place meanwhile.
SCORED_PAGES = re.compile(r"/|/partials/overview|/outreach|/partials/research/ranking|/partials/research/company/\d+/brief"
                          r"|/api/v1/research/(ranking|export\.csv)|/api/v1/outreach/real/.+")
KEPT_PAGES_FILE = "pages.pickle"  # written while the image is built (app.demo.warm), never by a visitor
CHANGES_PER_MINUTE, REQUESTS_PER_MINUTE, CHANGES_PER_MINUTE_TOTAL = 40, 400, 300
VOICE_FILES_PER_MINUTE = 60
# Domains that can never belong to anybody, so no real address is collected.
RESERVED_MAIL = re.compile(r"@(?:[a-z0-9-]+\.)*(?:example\.(?:com|org|net)|[a-z0-9-]+\.(?:test|example|invalid))$", re.IGNORECASE)
CALCULATOR_NOTICE = (
    "Öffentliche Demo einer Bewerbungs-Fallstudie, keine offizielle Seite von Bella&Bona. Bitte nur erfundene Angaben eintragen, E-Mail mit @example.com.",
    "Public demo of a recruitment case study, not an official Bella&Bona page. Please enter invented details only, with an @example.com address.")
NOT_HERE = "This is not available in the public demo."


@dataclass(frozen=True)
class DemoConfig:
    seed: Path = PROJECT_ROOT / "deploy" / "seed"
    run: Path = Path(tempfile.gettempdir()) / "bb-demo"
    public_origins: frozenset[str] = frozenset({"https://lunchbenefit.pages.dev"})


@dataclass
class _Space:
    """One database copy and the application on it."""

    folder: Path
    app: FastAPI
    lock: asyncio.Lock
    users: int = 0

    def close(self) -> None:
        state_ = self.app.state
        for part in (state_.creative, state_.research, state_.outreach):
            part.close()
        state_.engine.dispose()
        shutil.rmtree(self.folder, ignore_errors=True)


class Demo:
    def __init__(self, store: Store, config: DemoConfig = DemoConfig()) -> None:
        self.store, self.config = store, config
        self.base_folder = config.run / "seed"
        shutil.rmtree(config.run, ignore_errors=True)
        self._prepare_seed()
        self.pristine, self.version = self._prepare_pristine()
        self.config_dir = self._prepare_config()
        self.spaces: OrderedDict[str, _Space] = OrderedDict()
        self._empty: set[str] = set()  # sessions known to have nothing stored
        # Pages of the shared copy, which never changes: rendered once, because the free host has little processor.
        self._pages: OrderedDict[tuple, tuple[bytes, list]] = OrderedDict()
        self._changed = asyncio.Condition()
        self._rendering: set[tuple] = set()
        self._scoring, self._scored_for = asyncio.Lock(), None  # the day the scores of the shared copy are known to be of
        if (ready := config.seed / KEPT_PAGES_FILE).is_file():
            self._pages.update(pickle.loads(ready.read_bytes()))  # noqa: S301 - our own file from the image
        self._opening = asyncio.Lock()
        self._hits: defaultdict[str, deque[float]] = defaultdict(deque)
        self.base = self._space(self.base_folder, [])

    # ------------------------------------------------------------------ setup
    def _copy_seed(self, name: str, folder: Path) -> None:
        """The image holds the databases unpacked; a checkout holds them compressed only."""
        unpacked = self.config.seed / name
        if unpacked.is_file():
            shutil.copyfile(unpacked, folder / name)
        else:
            (folder / name).write_bytes(gzip.decompress((self.config.seed / f"{name}.gz").read_bytes()))

    def _prepare_seed(self) -> None:
        self.base_folder.mkdir(parents=True)
        for name in state.DATABASES:
            self._copy_seed(name, self.base_folder)

    def _prepare_pristine(self) -> tuple[Path, str]:
        """(the seed as published, which nothing ever writes to, and its version). Stored changes are read against it."""
        folder = self.config.seed
        if not all((folder / name).is_file() for name in migrate.TRACKED):
            folder = self.config.run / "pristine"
            folder.mkdir(parents=True)
            for name in migrate.TRACKED:
                self._copy_seed(name, folder)
        digest = hashlib.sha256()
        for name in migrate.TRACKED:
            digest.update((folder / name).read_bytes())
        return folder, digest.hexdigest()[:16]

    def _prepare_config(self) -> Path:
        """The configuration of the application, with the AI model switched off and no local paths."""
        folder = self.config.run / "config"
        shutil.copytree(PROJECT_ROOT / "config", folder)
        (folder / "providers.yaml").write_text(_without_model((folder / "providers.yaml").read_text(encoding="utf-8")), encoding="utf-8")
        return folder

    def _settings(self, folder: Path) -> Settings:
        return Settings(
            _env_file=None, app_env="demo", app_host=INNER_HOST, app_port=PORT, simulation_mode=True,
            database_url=f"sqlite:///{(folder / 'growth_os.db').as_posix()}", config_dir=str(self.config_dir),
            log_dir=str(self.config.run / "logs"), speech_dir=str(folder / "no-speech"), recordings_dir=str(folder / "recordings"),
            creatives_dir=str(self.config.seed / "creatives"), exports_dir=str(folder / "exports"),
            calculator_sync_url="", calculator_sync_key="")

    def _space(self, folder: Path, changes: list, sid: str = "") -> _Space:
        if folder != self.base_folder:
            folder.mkdir(parents=True, exist_ok=True)
            for name in state.DATABASES:
                # A plain copy of the unpacked seed, not of the shared copy that is in use.
                self._copy_seed(name, folder)
            if migrate.is_current(changes, self.version):
                state.apply(folder, changes)
                state.watch(folder)
            else:
                changes = self._carry_over(folder, changes, sid)
        app = create_app(self._settings(folder))
        app.state.demo = True
        app.state.research.recover()
        app.state.voice.recover()
        if folder != self.base_folder:
            _score_again(app, changes)
            state.forget(folder)
        return _Space(folder, app, asyncio.Lock())

    def _carry_over(self, folder: Path, changes: list, sid: str) -> list:
        """The stored rows are of an earlier release: what still applies is put into this one and stored in place of them."""
        state.watch(folder)
        migrate.migrate(folder, self.pristine, changes)
        kept = state.collect(folder, self.pristine, self.version)
        self.store.reset(sid)
        self.store.save(sid, kept)
        log.info("Demo changes of an earlier release: %d rows stored, %d kept", len(changes), len(kept))
        return kept

    async def _space_for(self, sid: str, *, change: bool) -> _Space:
        """The visitor's own copy if they have or are about to have changes, otherwise the shared one."""
        if not change and sid in self._empty and sid not in self.spaces:
            self.base.users += 1
            return self.base
        stored: list = []
        if sid not in self.spaces and sid not in self._empty:
            # Outside the lock: a slow store must not hold up the other visitors.
            stored = await run_in_threadpool(self.store.load, sid)
        async with self._opening:
            if space := self.spaces.get(sid):
                self.spaces.move_to_end(sid)
            else:
                if not stored and not change:
                    self._remember_empty(sid)
                    self.base.users += 1
                    return self.base
                self._empty.discard(sid)
                for old, other in list(self.spaces.items()):
                    if len(self.spaces) < MAX_APPS:
                        break
                    if not other.users:
                        del self.spaces[old]
                        await run_in_threadpool(other.close)
                space = self.spaces[sid] = await run_in_threadpool(self._space, self.config.run / "sessions" / sid[:32], stored, sid)
            space.users += 1
            return space

    def _remember_empty(self, sid: str) -> None:
        if len(self._empty) > 20_000:
            self._empty.clear()
        self._empty.add(sid)

    # ----------------------------------------------------------------- limits
    def _too_many(self, key: str, limit: int) -> bool:
        now, hits = time.monotonic(), self._hits[key]
        while hits and now - hits[0] > 60:
            hits.popleft()
        if len(hits) >= limit:
            return True
        hits.append(now)
        if len(self._hits) > 5_000:  # forget who was quiet for a minute, never the counters in use
            for quiet in [k for k, h in self._hits.items() if not h or now - h[-1] > 60]:
                del self._hits[quiet]
        return False

    # --------------------------------------------------------------- requests
    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            while (message := await receive())["type"] != "lifespan.shutdown":
                await send({"type": "lifespan.startup.complete"})
            await send({"type": "lifespan.shutdown.complete"})
            return
        if scope["type"] != "http":
            return
        response = await self.handle(Request(scope, receive))
        # Tells the entry proxy that the demo itself answered, and not the host's page for a sleeping service.
        response.headers["x-bb-demo"] = "1"
        await response(scope, receive, send)

    async def handle(self, request: Request) -> Response:
        method, path = request.method, request.url.path
        i18n.set_language(request.cookies.get(i18n.COOKIE))
        if path == "/healthz":
            return JSONResponse({"status": "ok"})
        if path.startswith("/static/") and policy.is_read(method):
            return await _forward(self.base.app, request, b"")
        # The first is set by the entry proxy: the host has a proxy of its own, which overwrites the others.
        client = (request.headers.get("x-demo-client") or request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                  or (request.client.host if request.client else ""))
        if path.startswith("/voices/") and policy.is_read(method):
            return self._voice_file(path.removeprefix("/voices/"), client)
        change = not policy.is_read(method)
        if self._too_many(f"all:{client}", REQUESTS_PER_MINUTE) or (change and (
                self._too_many(f"change:{client}", CHANGES_PER_MINUTE) or self._too_many("change", CHANGES_PER_MINUTE_TOTAL))):
            return _refuse(429, "Too many requests. Wait a minute and try again.")
        if change and not self._own_origin(request):
            return _refuse(403, "Requests from other websites are not allowed")

        sid_cookie = request.cookies.get(COOKIE, "")
        fresh = not re.fullmatch(r"[\w-]{32}", sid_cookie)
        if fresh:
            sid_cookie = secrets.token_urlsafe(24)
        sid = hashlib.sha256(sid_cookie.encode()).hexdigest()
        if fresh:
            self._remember_empty(sid)

        response = await self._answer(request, sid, method, path)
        if policy.changes_nothing(method, path):
            response.headers["Cache-Control"] = "no-store"  # the privacy notice says that answers are not kept
        if fresh:
            secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            response.set_cookie(COOKIE, sid_cookie, max_age=7 * 24 * 3600, httponly=True, samesite="lax", secure=secure)
        return response

    def _voice_file(self, name: str, client: str) -> Response:
        """A voice model or the runtime for it. Large and unchanging: the browser keeps it, and downloads are limited."""
        kind, file = voices.FILES.get(name), voices.FOLDER / name
        if kind is None or not file.is_file():
            return _refuse(404, NOT_HERE)
        if self._too_many(f"voices:{client}", VOICE_FILES_PER_MINUTE):
            return _refuse(429, "Too many requests. Wait a minute and try again.")
        return FileResponse(file, media_type=kind, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    async def _answer(self, request: Request, sid: str, method: str, path: str) -> Response:
        if path == "/demo/reset" and method == "POST":
            return await self._reset(sid)
        if path == "/analytics/plan.pdf" and method == "GET":
            return FileResponse(self.config.seed / "economics-one-page.pdf", media_type="application/pdf", filename="bella-bona-30-day-plan.pdf")
        if path in ("/calculator", "/lead-magnet/calculator") and method == "GET":
            return self._calculator(request)
        if path == "/privacy" and method == "GET":
            return self._privacy()  # on the public address the entry proxy answers with its published copy
        if not policy.allowed(method, path):
            status = 404 if policy.is_read(method) else 403
            if method == "GET" and "text/html" in request.headers.get("accept", ""):
                return _refuse_page(status, NOT_HERE)  # a person who followed or typed an address
            return _refuse(status, NOT_HERE)

        if method == "HEAD" and path == "/":
            # A probe needs no dashboard, daily ranking or visitor database.
            # The actual GET size varies by visitor. Never advertise a zero-length GET.
            response = Response(media_type="text/html", headers={"Cache-Control": "no-store"})
            del response.headers["content-length"]
            return response

        body = await _body(request, LARGER_BODIES.get(path, MAX_BODY))
        if body is None:
            return _refuse(413, "This request is too large for the public demo.")
        if path == "/api/v1/calculator/enquiries" and not _reserved_mail(body):
            return _refuse(422, "Public demo: use an invented address such as name@example.com. Real addresses are not accepted.")

        change = not policy.is_read(method) and not policy.changes_nothing(method, path)
        try:
            space = await self._space_for(sid, change=change)
        except StoreError as exc:
            log.error("%s", exc)
            return _refuse(503, "The demo storage does not answer. Try again in a moment.")
        try:
            if space is self.base:
                return await self._shared(request, body)
            async with space.lock:
                if not change:
                    return await _forward(space.app, request, body)
                # What reading noted is not the visitor's change. What could not be saved last time is still noted.
                if not (space.folder / "unsaved").exists():
                    await run_in_threadpool(state.forget, space.folder)
                response = await _forward(space.app, request, body)
                return await self._keep(sid, space) or response
        finally:
            space.users -= 1

    async def _score_today(self) -> None:
        """The first view of a day calculates every score again, for many seconds on the free host. It runs once, and before
        a page takes one of the few places and a database connection, so that the other pages go on meanwhile."""
        if self._scored_for == utc_now().date():
            return
        async with self._scoring:
            today = utc_now().date()
            if self._scored_for == today:
                return
            try:
                await run_in_threadpool(self.base.app.state.research.ranking)
                self._scored_for = today
            except Exception:  # the page itself then says what is missing
                log.warning("The scores could not be brought to today", exc_info=True)

    async def _shared(self, request: Request, body: bytes) -> Response:
        """A page of the shared copy, kept in memory after it was rendered once."""
        if request.method not in ("GET", "HEAD"):
            return await _forward(self.base.app, request, body)
        # Only the two cookies the application reads; others, for example of the hosting company, change nothing.
        cookies = tuple((k, request.cookies.get(k)) for k in (i18n.COOKIE, CAMPAIGN_COOKIE) if request.cookies.get(k))
        key = (request.url.path, request.url.query, cookies, request.headers.get("hx-request"))
        is_get = request.method == "GET"
        ticket = (request.method, key)
        if not (is_get and key in self._pages) and SCORED_PAGES.fullmatch(request.url.path):
            await self._score_today()

        def available() -> bool:
            return (is_get and key in self._pages) or (
                ticket not in self._rendering and len(self._rendering) < MAX_SHARED_RENDERS
            )

        async with self._changed:
            if not available():
                try:
                    async with asyncio.timeout(SHARED_WAIT_SECONDS):
                        await self._changed.wait_for(available)
                except TimeoutError:
                    message = ("Die Demo ist ausgelastet. Bitte versuchen Sie es gleich erneut."
                               if i18n.language() == "de" else "The demo is busy. Please try again shortly.")
                    refuse = _refuse_page if "text/html" in request.headers.get("accept", "") else _refuse
                    response = refuse(503, message)
                    response.headers["Retry-After"] = "2"
                    if not is_get:
                        response.body = b""
                    return response
            if is_get and (kept := self._pages.get(key)):
                self._pages.move_to_end(key)
                response = Response(kept[0])
                response.raw_headers = list(kept[1])
                return response
            self._rendering.add(ticket)

        try:
            response = await _forward(self.base.app, request, body)
            plain = response.headers.get("content-type", "").startswith("text/html") and "set-cookie" not in response.headers
            if is_get and response.status_code == 200 and plain:
                self._pages[key] = (response.body, list(response.raw_headers))
                while len(self._pages) > MAX_KEPT_PAGES:
                    self._pages.popitem(last=False)
            return response
        finally:
            async with self._changed:
                self._rendering.remove(ticket)
                self._changed.notify_all()

    async def _keep(self, sid: str, space: _Space) -> Response | None:
        """Saves what changed. None if that worked, otherwise what to tell the visitor."""
        changes = await run_in_threadpool(state.collect, space.folder, self.pristine, self.version)
        if not changes:
            return None
        try:
            await run_in_threadpool(self.store.save, sid, changes)
        except StoreFull as exc:
            log.warning("%s", exc)
            (space.folder / "unsaved").touch()
            return _refuse(429, "The demo storage limit is reached. Reset your demo data to continue.")
        except StoreError as exc:
            log.error("%s", exc)
            (space.folder / "unsaved").touch()
            return _refuse(503, "The demo storage does not answer. Try again in a moment.")
        await run_in_threadpool(state.forget, space.folder)
        (space.folder / "unsaved").unlink(missing_ok=True)
        return None

    async def _reset(self, sid: str) -> Response:
        async with self._opening:
            space = self.spaces.pop(sid, None)
        if space:
            while space.users:  # a request that is still running would save its change again
                await asyncio.sleep(0.05)
            await run_in_threadpool(space.close)
        try:
            await run_in_threadpool(self.store.reset, sid)
        except StoreError as exc:
            log.error("%s", exc)
            return _refuse(503, "The demo storage does not answer. Try again in a moment.")
        self._remember_empty(sid)
        return Response(status_code=303, headers={"Location": "/"})

    def _own_origin(self, request: Request) -> bool:
        origin = request.headers.get("origin")
        if origin is None:
            return True  # not a browser, and then there is no visitor's cookie to misuse
        host = request.headers.get("host", "").lower()
        return origin.lower() in self.config.public_origins or (bool(host) and urlsplit(origin.lower()).netloc == host)

    def _calculator(self, request: Request) -> Response:
        from app.web.lead_magnet import calculator_html

        language = request.query_params.get("lang") or request.cookies.get(i18n.COOKIE) or i18n.DEFAULT
        html = calculator_html(self.base.app.state.settings, submit_url="/api/v1/calculator/enquiries", preview=True,
                               font_base="/static/fonts", privacy_url="/privacy", notice=CALCULATOR_NOTICE, language=language)
        return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})

    def _privacy(self) -> Response:
        from app.web.lead_magnet import privacy_html

        controller = yaml.safe_load((self.config_dir / "calculator_public.yaml").read_text(encoding="utf-8"))
        return HTMLResponse(privacy_html(controller, font_base="/static/fonts"), headers={"Cache-Control": "no-store"})

    def close(self) -> None:
        for space in [*self.spaces.values(), self.base]:
            space.close()
        self.spaces.clear()


def _score_again(app: FastAPI, changes: list) -> None:
    """Scores are not stored: those of the companies a visitor decided about or corrected are calculated again."""
    companies = set()
    for change in changes:
        if change["db"] == "growth_os.db" and change["data"] is not None and change["tbl"] in ("companies", "human_approvals"):
            row = json.loads(change["data"])
            if change["tbl"] == "companies":
                companies.add(change["rid"])
            elif row.get("entity_type") == "research_fact":
                companies.add(row.get("entity_id"))
    for company in companies:
        try:
            app.state.research.results(company)
        except Exception:  # the page of this company then shows what is wrong; the visitor's copy still opens
            log.warning("The score of company %s was not calculated again", company, exc_info=True)


def _without_model(text: str) -> str:
    text = re.sub(r"(?m)^mode:.*$", "mode: disabled", text)
    return re.sub(r"(?m)^(active_provider|active_model):.*$", r"\1: null", text)


def _refuse(status: int, message: str) -> Response:
    return JSONResponse({"detail": i18n._(message), "code": "demo"}, status_code=status, headers={"Cache-Control": "no-store"})


def _refuse_page(status: int, message: str) -> Response:
    back = i18n._("Back to Overview")
    return HTMLResponse(
        f'<!doctype html><html lang="{i18n.language()}"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{status} · Bella&amp;Bona Growth OS</title><link rel="stylesheet" href="/static/css/app.css">'
        f'<main style="max-width:32rem;margin:15vh auto;padding:0 20px"><h1>{status}</h1><p>{html.escape(i18n._(message))}</p>'
        f'<p><a class="btn btn-primary" href="/">{html.escape(back)}</a></p>'
        f'<p><a href="/privacy{"" if i18n.language() == "de" else "#en"}">{html.escape(i18n._("Legal notice and privacy"))}</a></p></main></html>',
        status_code=status, headers={"Cache-Control": "no-store"})


def _reserved_mail(body: bytes) -> bool:
    try:
        email = json.loads(body)["email"]
    except (ValueError, KeyError, TypeError):
        return False
    return isinstance(email, str) and RESERVED_MAIL.search(email.strip()) is not None


async def _body(request: Request, limit: int = MAX_BODY) -> bytes | None:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return body


_PLACEHOLDER = re.compile(rb"\[name(?: \d+)? removed\]")
# Degrees left in front of the mark, the mark, the job title in brackets if there is one, and the words of an earlier score text.
_NAMED = re.compile(rb"((?:\b(?:Prof|Dr|Dipl|Ing|Kfm|Phil|[Mm]ed|h|c)\.[ -]?)*" + _PLACEHOLDER.pattern + rb"(?: \((?:[^()<>\n]|\([^()<>\n]*\))*\))?) (is named|wird genannt)")


async def _forward(app: FastAPI, request: Request, body: bytes) -> Response:
    """Hands the request to the application as if it came from this computer: the gateway has checked who sent it."""
    scope = dict(request.scope)
    scope.pop("extensions", None)  # otherwise a file is handed to the server by name and never passes through `send`
    drop = {b"host", b"origin", b"content-length"}
    scope["headers"] = [(k, v) for k, v in request.scope["headers"] if k not in drop] + [
        (b"host", f"{INNER_HOST}:{PORT}".encode()), (b"content-length", str(len(body)).encode())]
    query = scope.get("query_string", b"")
    # Recalculating the whole ranking is work for the local application.
    scope["query_string"] = b"&".join(p for p in query.split(b"&") if not p.startswith(b"recalculate="))
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            # Still connected. A disconnect here would cancel a file that is being streamed.
            await asyncio.Event().wait()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    start: dict = {}
    parts: list[bytes] = []

    async def send(message):
        if message["type"] == "http.response.start":
            start.update(message)
        elif message["type"] == "http.response.body":
            parts.append(message.get("body", b""))

    try:
        await app(scope, receive, send)
    except Exception:  # the application logs it, answers with 500 and raises it again
        if not start:
            raise
    response = Response(b"".join(parts), status_code=start["status"])
    response.raw_headers = list(start["headers"])
    if response.headers.get("content-type", "").startswith(("text/html", "text/csv", "text/markdown", "application/json")):
        shown = _without_placeholders(response.body, german=request.cookies.get("bb_lang") == "de")
        if shown != response.body:
            response.body = shown
            response.headers["content-length"] = str(len(shown))
    return response


def _without_placeholders(body: bytes, *, german: bool) -> bytes:
    """The seed marks every removed person. A visitor reads words instead of the mark. Stored score texts of the seed can
    still say that the marked person "is named": those become the label of a proposed contact."""
    body = _NAMED.sub(lambda m: (b"Vorgeschlagener Kontakt: " if m[2] == b"wird genannt" else b"Proposed contact: ") + m[1], body)
    words = "[Name in der öffentlichen Demo ausgeblendet]" if german else "[name hidden in the public demo]"
    return _PLACEHOLDER.sub(words.encode("utf-8"), body)


def build() -> Demo:
    url, key = os.environ.get("DEMO_STORE_URL", ""), os.environ.get("DEMO_STORE_KEY", "")
    config = DemoConfig()
    if origins := os.environ.get("DEMO_PUBLIC_ORIGINS"):
        config = DemoConfig(public_origins=frozenset(o.strip().lower().rstrip("/") for o in origins.split(",") if o.strip()))
    if url and key:
        return Demo(D1Store(url, key), config)
    if os.environ.get("DEMO_STORE") != "file":
        raise SystemExit("Set DEMO_STORE_URL and DEMO_STORE_KEY, or DEMO_STORE=file to try the demo on this computer.")
    return Demo(FileStore(PROJECT_ROOT / "data" / "demo-store.db"), config)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build(), host=os.environ.get("DEMO_HOST", "127.0.0.1"), port=PORT, proxy_headers=False, server_header=False, log_level="warning")
