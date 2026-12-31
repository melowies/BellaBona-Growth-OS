"""The research database, data/research.db: separate from the live database, with its own schema version.

One connection behind one lock does all the work of this process. It refers to live companies by `company_id` only and
is never attached to the live database.

A stored document is never changed. The same page with other content becomes a new row. Texts are kept once per content
hash and may be deleted later, together with the excerpts of the page; address, title, date and hash stay.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.errors import ConfigurationError
from app.db.base import utc_now
from app.research.dedupe import NEAR_MIN_CHARS, is_near_duplicate, numbers_in, simhash
from app.research.sources.base import OK, RESERVED, CollectedDocument
from app.settings import Settings

RESEARCH_DB = "research.db"
PAGE_BREAK = "\f"

_SCHEMA_V1 = """
CREATE TABLE research_companies (
    company_id INTEGER PRIMARY KEY, name TEXT NOT NULL, website TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE documents (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES research_companies(company_id),
    url TEXT NOT NULL, final_url TEXT, source TEXT NOT NULL, kind TEXT NOT NULL, content_type TEXT,
    title TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',
    published_on TEXT, published_method TEXT,
    publisher TEXT, official INTEGER NOT NULL, quality TEXT NOT NULL,
    retrieved_at TEXT NOT NULL,
    content_hash TEXT, simhash TEXT, text_chars INTEGER NOT NULL DEFAULT 0, pages INTEGER, truncated INTEGER NOT NULL DEFAULT 0,
    duplicate_of INTEGER REFERENCES documents(id),
    status TEXT NOT NULL, status_reason TEXT, structured_data TEXT
);
CREATE INDEX ix_documents_company_url ON documents (company_id, url, id);
CREATE INDEX ix_documents_hash ON documents (content_hash);
CREATE TABLE document_texts (content_hash TEXT PRIMARY KEY, body BLOB NOT NULL, stored_at TEXT NOT NULL);
CREATE TABLE http_cache (
    key TEXT PRIMARY KEY, url TEXT NOT NULL, final_url TEXT, status_code INTEGER NOT NULL, content_type TEXT,
    etag TEXT, last_modified TEXT, links BLOB, body TEXT, fetched_at TEXT NOT NULL
);
CREATE INDEX ix_http_cache_url ON http_cache (url);
CREATE TABLE website_proposals (
    company_id INTEGER NOT NULL, url TEXT NOT NULL, method TEXT NOT NULL, evidence TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (company_id, url)
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    options TEXT NOT NULL DEFAULT '{}', requested INTEGER NOT NULL DEFAULT 0, reason TEXT
);
CREATE TABLE job_companies (
    job_id INTEGER NOT NULL REFERENCES jobs(id), company_id INTEGER NOT NULL,
    stage TEXT NOT NULL, state TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    not_before TEXT, lease_until TEXT, last_error TEXT, seconds REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, company_id)
);
CREATE INDEX ix_job_companies_claim ON job_companies (state, stage, priority);
CREATE TABLE findings (
    id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, document_id INTEGER NOT NULL REFERENCES documents(id), page INTEGER,
    field TEXT NOT NULL, value TEXT, quotation TEXT, outcome TEXT NOT NULL, reason TEXT, details TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX ix_findings_company ON findings (company_id, field);
CREATE TABLE facts (
    id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, field TEXT NOT NULL, value TEXT, confidence TEXT, state TEXT NOT NULL,
    finding_ids TEXT NOT NULL DEFAULT '[]', details TEXT NOT NULL DEFAULT '{}', as_of TEXT NOT NULL
);
CREATE INDEX ix_facts_company ON facts (company_id, field);
CREATE TABLE scores (
    id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL, rules_version TEXT NOT NULL, config_hash TEXT NOT NULL,
    facts_hash TEXT NOT NULL, as_of TEXT NOT NULL, eligibility TEXT NOT NULL, total REAL, possible REAL,
    components TEXT NOT NULL DEFAULT '{}', missing TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '[]', explanation TEXT
);
CREATE INDEX ix_scores_company ON scores (company_id, as_of)
"""
# The claim index follows the order in which work is handed out. `job_stages` counts how often a stage began and ended.
_SCHEMA_V2 = """
DROP INDEX ix_job_companies_claim;
CREATE INDEX ix_job_companies_claim ON job_companies (job_id, state, stage, priority DESC, company_id);
CREATE TABLE job_stages (
    job_id INTEGER NOT NULL REFERENCES jobs(id), company_id INTEGER NOT NULL, stage TEXT NOT NULL,
    started INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0, seconds REAL, finished_at TEXT,
    result TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (job_id, company_id, stage)
);
CREATE INDEX ix_job_stages_times ON job_stages (stage, finished_at)
"""
# What was asked per company and what came back, so that a resumed or later run does not ask again.
_SCHEMA_V3 = """
CREATE TABLE searches (
    company_id INTEGER NOT NULL, source TEXT NOT NULL, query TEXT NOT NULL, asked_at TEXT NOT NULL, answer TEXT NOT NULL,
    PRIMARY KEY (company_id, source, query)
)
"""
# Rows of `scores` never change. This says which one holds, and for which day it was last calculated.
_SCHEMA_V4 = """
CREATE TABLE score_days (
    company_id INTEGER PRIMARY KEY, score_id INTEGER NOT NULL REFERENCES scores(id), rules_version TEXT NOT NULL, as_of TEXT NOT NULL
)
"""
# One entry per version, in order. Never edit an entry that was released: add the next one.
MIGRATIONS: tuple[str, ...] = (_SCHEMA_V1, _SCHEMA_V2, _SCHEMA_V3, _SCHEMA_V4)


@dataclass(frozen=True)
class SavedDocument:
    id: int
    status: str
    duplicate_of: int | None = None
    is_new: bool = True


@dataclass(frozen=True)
class PageState:
    fetched_at: datetime
    final_url: str | None
    etag: str | None
    last_modified: str | None
    links: tuple[tuple[str, str], ...]
    kind: str


def research_db_path(settings: Settings) -> Path:
    """Next to the live database, so a test or a copy never touches the real research data."""
    live = settings.sqlite_path()
    return (live.parent if live else settings.project_root / "data") / RESEARCH_DB


def _page_key(company_id: int, url: str) -> str:
    """Per company: two companies may share a website, and each needs the validators of the text it holds."""
    return f"page:{company_id}:{url}"


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


class ResearchStore:
    def __init__(self, path: Path, *, live_db: Path | None = None, migrations: Sequence[str] = MIGRATIONS) -> None:
        if live_db is not None and (
            path.resolve() == live_db.resolve() or (path.exists() and live_db.exists() and path.samefile(live_db))
        ):
            raise ConfigurationError("The research database must not be the live database")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._in_transaction = False
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self._db.row_factory = sqlite3.Row
        try:
            self._prepare(migrations)
        except BaseException:
            self._db.close()
            raise

    def _prepare(self, migrations: Sequence[str]) -> None:
        tables = {row[0] for row in self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        version = self.schema_version
        if version == 0 and tables:
            raise ConfigurationError(f"{self.path.name} holds other data and is not a research database")
        if version > len(migrations):
            raise ConfigurationError(f"{self.path.name} has schema {version}, this program knows {len(migrations)}. Update the program")
        if version and (problem := self._db.execute("PRAGMA quick_check(1)").fetchone()[0]) != "ok":
            raise ConfigurationError(f"{self.path.name} is damaged: {problem}")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.execute("PRAGMA foreign_keys = ON")
        if 0 < version < len(migrations):
            self._backup(version)
        for number in range(version + 1, len(migrations) + 1):
            with self.transaction() as db:
                for statement in migrations[number - 1].split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute(f"PRAGMA user_version = {number:d}")

    def _backup(self, version: int) -> None:
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        target = sqlite3.connect(folder / f"{self.path.stem}-v{version}-{utc_now():%Y%m%d-%H%M%S-%f}.db")
        try:
            self._db.backup(target)
        finally:
            target.close()

    @property
    def schema_version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> ResearchStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """All or nothing. Nested calls join the outer transaction."""
        with self._lock:
            if self._in_transaction:
                yield self._db
                return
            self._db.execute("BEGIN IMMEDIATE")
            self._in_transaction = True
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            finally:
                self._in_transaction = False

    def query(self, sql: str, parameters: Sequence[object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, parameters).fetchall()

    # ---------------------------------------------------------------- companies
    def remember_company(self, company_id: int, name: str, website: str | None) -> bool:
        """Keep a copy of name and website. True if they differ from the last copy, so older results may be outdated."""
        with self.transaction() as db:
            old = db.execute("SELECT name, website FROM research_companies WHERE company_id = ?", (company_id,)).fetchone()
            db.execute(
                "INSERT INTO research_companies VALUES (?, ?, ?, ?) ON CONFLICT (company_id) DO UPDATE SET"
                " name = excluded.name, website = excluded.website, updated_at = excluded.updated_at",
                (company_id, name, website, iso(utc_now())),
            )
        return old is not None and (old["name"], old["website"]) != (name, website)

    def propose_website(self, company_id: int, url: str, method: str, evidence: str) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO website_proposals VALUES (?, ?, ?, ?, ?)", (company_id, url, method, evidence, iso(utc_now())))

    # ----------------------------------------------------------------- searches
    def answer(self, company_id: int, source: str, query: str, not_before: datetime) -> object | None:
        """The stored answer to a question, or None if it was not asked since then."""
        rows = self.query(
            "SELECT answer FROM searches WHERE company_id = ? AND source = ? AND query = ? AND asked_at >= ?", (company_id, source, query, iso(not_before)))
        return json.loads(rows[0]["answer"]) if rows else None

    def remember_answer(self, company_id: int, source: str, query: str, answer: object) -> None:
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?, ?)",
                       (company_id, source, query, iso(utc_now()), json.dumps(answer, ensure_ascii=False)))

    def page_links(self, company_id: int, source: str) -> list[tuple[str, str]]:
        """Address and text of the links on the stored pages of one source."""
        rows = self.query(
            "SELECT DISTINCT c.links FROM http_cache c JOIN documents d ON c.key = 'page:' || d.company_id || ':' || d.url"
            " WHERE d.company_id = ? AND d.source = ? AND d.status = ? AND c.links IS NOT NULL", (company_id, source, OK))
        return list(dict.fromkeys((url, text) for row in rows for url, text in json.loads(zlib.decompress(row["links"]))))

    # ---------------------------------------------------------------- documents
    def latest(self, company_id: int, url: str) -> sqlite3.Row | None:
        rows = self.query("SELECT * FROM documents WHERE company_id = ? AND url = ? ORDER BY id DESC LIMIT 1", (company_id, url))
        return rows[0] if rows else None

    def readable_pages(self, company_id: int, source: str) -> list[tuple[str, str | None, str]]:
        """Address, final address and kind of every page whose newest version was read."""
        return [tuple(row) for row in self.query(
            "SELECT d.url, d.final_url, d.kind FROM documents d WHERE d.company_id = ? AND d.source = ? AND d.status = ?"
            " AND d.id = (SELECT max(n.id) FROM documents n WHERE n.company_id = d.company_id AND n.url = d.url) ORDER BY d.id",
            (company_id, source, OK))]

    def text_pages(self, content_hash: str | None) -> tuple[str, ...] | None:
        """The text by page (web pages have one), or None if it was never stored or has been deleted."""
        rows = self.query("SELECT body FROM document_texts WHERE content_hash = ?", (content_hash,)) if content_hash else []
        return tuple(zlib.decompress(rows[0]["body"]).decode("utf-8").split(PAGE_BREAK)) if rows else None

    def has_text(self, document: sqlite3.Row) -> bool:
        """Whether the text of this document, or of the one it is a copy of, can still be read."""
        if document["duplicate_of"] is not None:
            document = self.query("SELECT * FROM documents WHERE id = ?", (document["duplicate_of"],))[0]
        return bool(self.query("SELECT 1 FROM document_texts WHERE content_hash = ?", (document["content_hash"],)))

    def page_state(self, company_id: int, url: str) -> PageState | None:
        """What the last request of a page left behind, or None if its text cannot be read: then it is needed in full."""
        document = self.latest(company_id, url)
        if document is None or document["status"] != OK or not self.has_text(document):
            return None
        rows = self.query("SELECT * FROM http_cache WHERE key = ?", (_page_key(company_id, url),))
        if not rows:
            return None
        row = rows[0]
        links = json.loads(zlib.decompress(row["links"])) if row["links"] else []
        return PageState(
            fetched_at=datetime.fromisoformat(row["fetched_at"]), final_url=row["final_url"], etag=row["etag"],
            last_modified=row["last_modified"], links=tuple((address, text) for address, text in links), kind=document["kind"],
        )

    @staticmethod
    def _remember_page(db: sqlite3.Connection, company_id: int, document: CollectedDocument) -> None:
        links = zlib.compress(json.dumps(document.links).encode("utf-8")) if document.links else None
        db.execute(
            "INSERT OR REPLACE INTO http_cache (key, url, final_url, status_code, content_type, etag, last_modified, links, fetched_at)"
            " VALUES (?, ?, ?, 200, ?, ?, ?, ?, ?)",
            (_page_key(company_id, document.url), document.url, document.final_url, document.content_type, document.etag, document.last_modified,
             links, iso(document.retrieved_at)),
        )

    def save(self, company_id: int, document: CollectedDocument) -> SavedDocument:
        """Store a document unless its newest version already says the same. The company must be remembered first."""
        with self.transaction() as db:
            last = self.latest(company_id, document.url)
            if last is not None and last["status"] == document.status == OK and last["source"] != document.source:
                # The same page with another standing: a person has confirmed the proposed website, or removed it again.
                db.execute("UPDATE documents SET source = ?, official = ?, quality = ?, publisher = ?, description = ? WHERE id = ?", (
                    document.source, int(document.official), document.quality, document.publisher, document.description, last["id"]))
            if document.unchanged:
                if last is None:
                    raise ValueError("an unchanged document must have been stored before")
                moment = iso(document.retrieved_at)
                db.execute("UPDATE http_cache SET fetched_at = ? WHERE key = ? AND fetched_at < ?", (moment, _page_key(company_id, document.url), moment))
                return SavedDocument(last["id"], last["status"], last["duplicate_of"], is_new=False)
            if document.status == OK:
                self._remember_page(db, company_id, document)
            if document.status == RESERVED:
                self._drop_texts_of(db, company_id, document.url)
            digest = document.content_hash
            if last is not None and (last["status"], last["content_hash"], last["status_reason"]) == (document.status, digest, document.status_reason):
                db.execute(  # deleted together with the text
                    "UPDATE documents SET structured_data = ?, description = ? WHERE id = ? AND structured_data IS NULL AND description = ''",
                    (document.structured_data, document.description, last["id"]))
                if document.status != OK or self.has_text(last):
                    return SavedDocument(last["id"], last["status"], last["duplicate_of"], is_new=False)
                if last["duplicate_of"] is None:  # the text was deleted after its time and the page is read again
                    self._put_text(db, digest, document)
                    return SavedDocument(last["id"], last["status"], is_new=False)
                # A copy whose original is gone stands on its own from now on, as a new row.
            duplicate_of = self._original(db, company_id, document) if document.status == OK else None
            if document.status == OK and duplicate_of is None:
                self._put_text(db, digest, document)
            row = db.execute(
                "INSERT INTO documents (company_id, url, final_url, source, kind, content_type, title, description, published_on,"
                " published_method, publisher, official, quality, retrieved_at, content_hash, simhash, text_chars, pages, truncated,"
                " duplicate_of, status, status_reason, structured_data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (company_id, document.url, document.final_url, document.source, document.kind, document.content_type, document.title,
                 document.description, document.published_on, document.published_method, document.publisher, int(document.official),
                 document.quality, iso(document.retrieved_at), digest, f"{simhash(document.text):016x}" if document.status == OK else None,
                 len(document.text), len(document.pages) if document.paged else None, int(document.truncated), duplicate_of,
                 document.status, document.status_reason, document.structured_data),
            )
            return SavedDocument(row.lastrowid, document.status, duplicate_of)

    @staticmethod
    def _put_text(db: sqlite3.Connection, digest: str | None, document: CollectedDocument) -> None:
        body = zlib.compress(PAGE_BREAK.join(document.pages).encode("utf-8"), 6)
        db.execute("INSERT OR IGNORE INTO document_texts VALUES (?, ?, ?)", (digest, body, iso(utc_now())))

    def _original(self, db: sqlite3.Connection, company_id: int, document: CollectedDocument) -> int | None:
        """The older document of this company with the same or almost the same text, if that text can still be read."""
        older = db.execute(
            "SELECT d.id, d.url, d.content_hash, d.simhash, d.text_chars, d.id = (SELECT max(n.id) FROM documents n"
            "  WHERE n.company_id = d.company_id AND n.url = d.url AND n.status = d.status) AS newest"
            " FROM documents d JOIN document_texts t USING (content_hash)"
            " WHERE d.company_id = ? AND d.status = ? AND d.duplicate_of IS NULL ORDER BY d.id",
            (company_id, OK),
        ).fetchall()
        for row in older:
            if row["content_hash"] == document.content_hash:
                return row["id"]
        if len(document.text) <= NEAR_MIN_CHARS:
            return None
        fingerprint, numbers = simhash(document.text), numbers_in(document.text)
        for row in older:
            # A small change of the same page is news, such as another managing director, and an outdated version of
            # another page is no source for this one.
            if row["url"] == document.url or not row["newest"]:
                continue
            if row["text_chars"] > NEAR_MIN_CHARS and is_near_duplicate(fingerprint, int(row["simhash"], 16)):
                # Pages built from one template differ in the figures that matter, so those are never folded together.
                if numbers_in("\n".join(self.text_pages(row["content_hash"]) or ())) == numbers:
                    return row["id"]
        return None

    # ----------------------------------------------------------------- deletion
    def _drop_texts_of(self, db: sqlite3.Connection, company_id: int, url: str) -> None:
        """The owner now reserves this page: its text goes, unless another address offers the same text openly."""
        hashes = db.execute(
            "SELECT DISTINCT content_hash FROM documents WHERE company_id = ? AND url = ? AND status = ?", (company_id, url, OK)
        ).fetchall()
        for (digest,) in hashes:
            elsewhere = db.execute(
                "SELECT 1 FROM documents d WHERE d.content_hash = ? AND d.status = ? AND NOT (d.company_id = ? AND d.url = ?)"
                " AND d.id = (SELECT max(id) FROM documents n WHERE n.company_id = d.company_id AND n.url = d.url)",
                (digest, OK, company_id, url),
            ).fetchone()
            if elsewhere is None:
                self._delete_text(db, digest)
        self._clear_excerpts(db, "company_id = ? AND url = ?", (company_id, url))
        db.execute("DELETE FROM http_cache WHERE key = ?", (_page_key(company_id, url),))

    @staticmethod
    def _clear_excerpts(db: sqlite3.Connection, where: str, parameters: Sequence[object]) -> None:
        """JSON-LD and description are copies from the page as well."""
        db.execute(f"UPDATE documents SET structured_data = NULL, description = '' WHERE {where}", parameters)

    @classmethod
    def _delete_text(cls, db: sqlite3.Connection, digest: str) -> None:
        """Delete a text together with the validators of its pages, so that no "not modified" answer hides the gap."""
        db.execute(
            "DELETE FROM http_cache WHERE body IS NULL AND url IN (SELECT url FROM documents WHERE content_hash = :h"
            " OR duplicate_of IN (SELECT id FROM documents WHERE content_hash = :h))", {"h": digest},
        )
        cls._clear_excerpts(db, "content_hash = ? OR duplicate_of IN (SELECT id FROM documents WHERE content_hash = ?)", (digest, digest))
        db.execute("DELETE FROM document_texts WHERE content_hash = ?", (digest,))

    def delete_old_texts(self, older_than_days: int, *, now: datetime | None = None, dry_run: bool = False) -> int:
        """Delete page texts last retrieved before the limit and return their number. Their JSON-LD
        excerpts and descriptions go with them; addresses, titles, dates, hashes and quotations stay. With `dry_run` they are only counted."""
        limit = iso((now or utc_now()) - timedelta(days=older_than_days))
        with self.transaction() as db:
            hashes = [row[0] for row in db.execute(
                "SELECT t.content_hash FROM document_texts t WHERE t.stored_at < :limit AND NOT EXISTS ("
                "  SELECT 1 FROM documents d LEFT JOIN documents o ON o.id = d.duplicate_of"
                "  LEFT JOIN http_cache c ON c.key = 'page:' || d.company_id || ':' || d.url"
                "  WHERE (d.content_hash = t.content_hash OR o.content_hash = t.content_hash)"
                "  AND (d.retrieved_at >= :limit OR c.fetched_at >= :limit))", {"limit": limit},
            ).fetchall()]
            for digest in () if dry_run else hashes:
                self._delete_text(db, digest)
        return len(hashes)

    # --------------------------------------------------------------- statistics
    def summary(self) -> dict[str, int]:
        rows = self.query("SELECT CASE WHEN duplicate_of IS NOT NULL THEN 'duplicate' ELSE status END AS s, count(*) AS n FROM documents GROUP BY s")
        return {row["s"]: row["n"] for row in rows}
