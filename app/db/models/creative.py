from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, false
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

    brief: Mapped["CreativeBrief"] = relationship(back_populates="assets")
