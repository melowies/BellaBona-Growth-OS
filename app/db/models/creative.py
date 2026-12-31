from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.db.models.enums import CreativeAssetStatus, CreativeBriefStatus, string_enum

if TYPE_CHECKING:
    from app.db.models.campaign import Campaign


class CreativeBrief(TimestampMixin, Base):
    __tablename__ = "creative_briefs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    audience: Mapped[str] = mapped_column(Text, nullable=False)
    key_message: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(
        String(10), nullable=False, default="de", server_default="de"
    )
    status: Mapped[CreativeBriefStatus] = mapped_column(
        string_enum(CreativeBriefStatus),
        nullable=False,
        default=CreativeBriefStatus.DRAFT,
        server_default=CreativeBriefStatus.DRAFT.value,
        index=True,
    )
    # Keys of personas.yaml and creative.yaml. Empty for briefs from before the Creative Studio.
    persona_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    angle_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    hook_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    format_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # Set for briefs that were created together.
    batch_key: Mapped[str | None] = mapped_column(String(40), nullable=True)

    campaign: Mapped["Campaign"] = relationship(back_populates="creative_briefs")
    assets: Mapped[list["CreativeAsset"]] = relationship(
        back_populates="brief", cascade="all, delete-orphan"
    )


class CreativeAsset(TimestampMixin, Base):
    __tablename__ = "creative_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brief_id: Mapped[int] = mapped_column(
        ForeignKey("creative_briefs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    asset_type: Mapped[str] = mapped_column(String(60), nullable=False)
    format: Mapped[str] = mapped_column(String(60), nullable=False)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[CreativeAssetStatus] = mapped_column(
        string_enum(CreativeAssetStatus),
        nullable=False,
        default=CreativeAssetStatus.DRAFT,
        server_default=CreativeAssetStatus.DRAFT.value,
        index=True,
    )
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )
    # Production: queued, copy, render, check, done or failed.
    render_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # "model" or "prepared", and why the prepared text was used.
    copy_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    copy_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    files: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    # "passed" or "rejected", with one entry per check.
    check_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    check_report: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    # Results of a test, entered by a person. Sample figures are marked as simulated.
    impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    leads: Mapped[int | None] = mapped_column(Integer, nullable=True)
    figures_simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())

    brief: Mapped["CreativeBrief"] = relationship(back_populates="assets")
