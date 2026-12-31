from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, CheckConstraint, Float, ForeignKey, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.db.models.enums import ScoreTier, string_enum

if TYPE_CHECKING:
    from app.db.models.company import Company


class LeadScore(TimestampMixin, Base):
    __tablename__ = "lead_scores"
    __table_args__ = (
        CheckConstraint("score >= 0 AND score <= 100", name="score_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    score: Mapped[float] = mapped_column(Float, nullable=False)
    tier: Mapped[ScoreTier] = mapped_column(
        string_enum(ScoreTier),
        nullable=False,
        default=ScoreTier.COLD,
        server_default=ScoreTier.COLD.value,
        index=True,
    )
    scoring_version: Mapped[str] = mapped_column(String(40), nullable=False)
    components: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    explanation: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    is_simulated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false(), index=True
    )

    company: Mapped["Company"] = relationship(back_populates="lead_score")
