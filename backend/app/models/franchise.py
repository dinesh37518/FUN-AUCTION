import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.era import Season


class Franchise(TimestampMixin, Base):
    """Master franchise record preserving distinct historical team identities."""

    __tablename__ = "franchises"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'defunct', 'suspended', 'renamed', 'provisional', 'inactive')",
            name="valid_franchise_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    short_name: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_custom: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")

    season_franchises: Mapped[list["SeasonFranchise"]] = relationship(back_populates="franchise")


class SeasonFranchise(TimestampMixin, Base):
    """Season-scoped franchise participation record."""

    __tablename__ = "season_franchises"
    __table_args__ = (
        UniqueConstraint("season_id", "franchise_id", name="uq_season_franchises_season_franchise"),
        UniqueConstraint("season_id", "display_order", name="uq_season_franchises_season_order"),
        CheckConstraint(
            "participation_type IN ('historical', 'custom_expansion', 'provisional')",
            name="valid_participation_type",
        ),
        CheckConstraint("display_order >= 1", name="positive_display_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    season_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    participation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    is_historical: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)

    season: Mapped["Season"] = relationship(back_populates="season_franchises")
    franchise: Mapped["Franchise"] = relationship(back_populates="season_franchises")
