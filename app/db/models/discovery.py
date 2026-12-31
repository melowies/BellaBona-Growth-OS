"""Phase 3 tables: discovery runs, their event log, user-added cities and the HTTP response cache."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UTCDateTime, utc_now


class DiscoveryRun(TimestampMixin, Base):
    __tablename__ = "discovery_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    city_key: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    city_name: Mapped[str] = mapped_column(String(120), nullable=False)
    center_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    center_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    criteria: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="queued", index=True)
    phase: Mapped[str | None] = mapped_column(String(40), nullable=True)
    current_provider: Mapped[str | None] = mapped_column(String(60), nullable=True)
    counters: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    providers: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    elapsed_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    target_reached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sources_exhausted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    rerun_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class DiscoveryEvent(Base):
    __tablename__ = "discovery_events"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_discovery_events_run_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("discovery_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)
    level: Mapped[str] = mapped_column(String(10), nullable=False, default="info")
    phase: Mapped[str | None] = mapped_column(String(40), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(60), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class SearchCity(TimestampMixin, Base):
    """A city added at runtime (no code or YAML edit). Config cities are not duplicated here."""

    __tablename__ = "search_cities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    country: Mapped[str] = mapped_column(String(80), nullable=False, default="Germany")
    country_code: Mapped[str] = mapped_column(String(2), nullable=False, default="DE")
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    default_radius_km: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)


class HttpCacheEntry(Base):
    __tablename__ = "http_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utc_now)


class DiscoveryRunCompany(Base):
    """Which companies a run touched and how: the exact basis of per-run statistics.

    `outcome` is "inserted" when the run created the company and "updated" when it already existed
    in the campaign before the run. A company is listed once per run.
    """

    __tablename__ = "discovery_run_companies"
    __table_args__ = (UniqueConstraint("run_id", "company_id", name="uq_discovery_run_company"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("discovery_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    outcome: Mapped[str] = mapped_column(String(10), nullable=False)
