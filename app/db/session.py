from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.settings import Settings

_MEMORY_SQLITE_URLS = {"sqlite://", "sqlite:///:memory:"}


def _is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")


def _is_memory_sqlite_url(url: str) -> bool:
    return url in _MEMORY_SQLITE_URLS or url.endswith(":memory:")


def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def create_db_engine(url: str, *, echo: bool = False) -> Engine:
    if _is_sqlite_url(url):
        kwargs: dict = {
            "echo": echo,
            "future": True,
            "connect_args": {"check_same_thread": False, "timeout": 30},
        }
        if _is_memory_sqlite_url(url):
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
        return engine
    return create_engine(url, echo=echo, future=True, pool_pre_ping=True)


def create_engine_from_settings(settings: Settings, *, echo: bool = False) -> Engine:
    sqlite_path = settings.sqlite_path()
    if sqlite_path is not None:
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return create_db_engine(settings.resolved_database_url(), echo=echo)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )


@contextmanager
def session_scope(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
