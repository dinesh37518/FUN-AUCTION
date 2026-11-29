import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.auction import AuctionEvent
    from app.models.franchise import SeasonFranchise
    from app.models.governance import DataImportJob, RuleProfile
    from app.models.match import Match, PlayerSeasonStatistics
    from app.models.player import PlayerSeason, PlayerTeamHistory


class Era(TimestampMixin, Base):
    """Historical or modern auction era grouping seasons."""

    __tablename__ = "eras"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'planned', 'archived')", name="valid_era_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")

    seasons: Mapped[list["Season"]] = relationship(back_populates="era")


class Season(TimestampMixin, Base):
    """IPL season edition (2008-2026 historical archive + provisional 2027)."""

    __tablename__ = "seasons"
    __table_args__ = (
        CheckConstraint("year >= 2008 AND year <= 2100", name="valid_season_year"),
        CheckConstraint(
            "status IN ('completed', 'active', 'planned', 'provisional', 'archived')",
            name="valid_season_status",
        ),
        CheckConstraint(
            "data_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_season_data_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    era_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("eras.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    edition_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="planned")
    data_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    era: Mapped["Era"] = relationship(back_populates="seasons")
    season_franchises: Mapped[list["SeasonFranchise"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    player_seasons: Mapped[list["PlayerSeason"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    player_team_history: Mapped[list["PlayerTeamHistory"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    auction_events: Mapped[list["AuctionEvent"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    matches: Mapped[list["Match"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    player_season_statistics: Mapped[list["PlayerSeasonStatistics"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    rule_profiles: Mapped[list["RuleProfile"]] = relationship(
        back_populates="season",
        cascade="all, delete-orphan",
    )
    import_jobs: Mapped[list["DataImportJob"]] = relationship(back_populates="season")
