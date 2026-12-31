"""Fetches the enquiries of the public calculator and turns each into a lead, a CRM entry and a task, exactly once.

The application calls out; nothing can call in. An enquiry is deleted from the public store only after it is committed
here. What arrives is untrusted and is checked again with the rules of the local form.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.api.routes.lead_magnet import EnquiryRequest
from app.core.errors import ConfigurationError, GrowthOSError
from app.core.logging import get_logger
from app.db.models import Campaign
from app.modules.lead_magnet.service import Enquiry, take_enquiry
from app.settings import Settings

logger = get_logger("app.modules.lead_magnet.sync")

INTERVAL_SECONDS = 60
# Domains that can never receive mail (RFC 2606 and 6761). An enquiry with one of them is a test and is stored as such.
TEST_DOMAINS = ("example.com", "example.org", "example.net")
TEST_ENDINGS = (".test", ".example", ".invalid", ".localhost")


class Store(Protocol):
    def pending(self) -> list[dict[str, Any]]: ...

    def imported(self, ids: Sequence[str]) -> None: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:  # the key must never follow to another address
        return None


class RemoteStore:
    def __init__(self, url: str, key: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            raise ConfigurationError("The address of the public calculator must start with https://")
        self._url, self._key = url.rstrip("/") + "/api/sync", key
        self._opener = urllib.request.build_opener(_NoRedirect)

    def _call(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = urllib.request.Request(
            self._url, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json", "User-Agent": "lunchbenefit-sync"})
        with self._opener.open(request, timeout=20) as response:
            return json.loads(response.read(2_000_000))

    def pending(self) -> list[dict[str, Any]]:
        return list(self._call()["enquiries"])

    def imported(self, ids: Sequence[str]) -> None:
        self._call({"imported": list(ids)})


@dataclass(frozen=True)
class SyncResult:
    at: datetime
    imported: int = 0
    repeated: int = 0
    refused: int = 0
    error: str = ""


def is_test_address(email: str) -> bool:
    domain = email.rsplit("@", 1)[-1].lower()
    return domain in TEST_DOMAINS or domain.endswith(TEST_ENDINGS)


def _enquiry(item: dict[str, Any]) -> Enquiry:
    body = EnquiryRequest(
        id=item["id"], name=item["name"], company=item["company"], email=item["email"], employees=item["employees"], consent=True,
        calculation="".join(c for c in str(item.get("calculation") or "") if c.isprintable()))
    sent = datetime.fromtimestamp(int(item["created_ms"]) / 1000, timezone.utc)
    note = f"{body.calculation} (public page, sent {sent:%Y-%m-%d %H:%M} UTC)".strip()
    return Enquiry(body.id, body.name, body.company, body.email, body.employees, True, note)


def sync_once(sessions: sessionmaker[Session], store: Store) -> SyncResult:
    now = datetime.now(timezone.utc)
    done: list[str] = []
    imported = repeated = refused = 0
    try:
        for item in store.pending():
            try:
                enquiry = _enquiry(item)
                with sessions() as session:
                    campaign = session.scalar(select(Campaign).order_by(Campaign.is_default.desc(), Campaign.id).limit(1))
                    if campaign is None:
                        return SyncResult(now, error="Create a campaign first")
                    result = take_enquiry(session, campaign, enquiry, is_simulated=is_test_address(enquiry.email))
                    session.commit()
            except (ValidationError, GrowthOSError, SQLAlchemyError, KeyError, TypeError, ValueError, OverflowError) as exc:
                refused += 1  # it stays in the public store, so nothing is lost
                logger.warning("An enquiry of the public calculator was not imported: %s", type(exc).__name__)
                continue
            done.append(enquiry.external_id)
            imported, repeated = imported + result.created, repeated + (not result.created)
        if done:
            store.imported(done)
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
        code = getattr(exc, "code", None)
        return SyncResult(now, imported, repeated, refused, f"HTTP {code}" if code else "The public calculator could not be reached")
    return SyncResult(now, imported, repeated, refused)


def store_from(settings: Settings) -> RemoteStore | None:
    """None while the public calculator is not set up."""
    key = settings.calculator_sync_key.get_secret_value()
    if not settings.calculator_sync_url or not key:
        return None
    return RemoteStore(settings.calculator_sync_url, key)


class CalculatorSync:
    """Looks for new enquiries every minute while the application runs."""

    def __init__(self, sessions: sessionmaker[Session], settings: Settings, store: Callable[[Settings], Store | None] = store_from) -> None:
        self._sessions, self._settings, self._make = sessions, settings, store
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last: SyncResult | None = None
        self.configured = False

    def start(self) -> None:
        try:
            store = self._make(self._settings)
        except ConfigurationError as exc:
            self.configured, self.last = True, SyncResult(datetime.now(timezone.utc), error=exc.message)
            return
        if store is None:
            return
        self.configured = True
        self._thread = threading.Thread(target=self._run, args=(store,), name="calculator-sync", daemon=True)
        self._thread.start()

    def _run(self, store: Store) -> None:
        while not self._stop.is_set():
            try:
                self.last = sync_once(self._sessions, store)
            except Exception:  # the next minute tries again
                logger.exception("Fetching the enquiries of the public calculator failed")
            self._stop.wait(INTERVAL_SECONDS)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
