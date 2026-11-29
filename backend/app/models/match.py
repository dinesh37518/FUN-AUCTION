from datetime import date
from decimal import Decimal
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.era import Season
    from app.models.franchise import Franchise
    from app.models.player import Player


class Match(TimestampMixin, Base):
    """Historical IPL match record."""

    __tablename__ = "matches"
    __table_args__ = (
        CheckConstraint(
            "match_status IN ('scheduled', 'completed', 'no_result', 'abandoned', 'cancelled', 'unknown')",
            name="valid_match_status",
        ),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_match_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    season_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    match_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    venue: Mapped[str | None] = mapped_column(String(150), nullable=True)
    home_franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    away_franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    match_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="completed",
    )
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )
    external_match_ref: Mapped[str | None] = mapped_column(
        String(120),
        unique=True,
        nullable=True,
        index=True,
    )

    season: Mapped["Season"] = relationship(back_populates="matches")
    home_franchise: Mapped["Franchise | None"] = relationship(foreign_keys=[home_franchise_id])
    away_franchise: Mapped["Franchise | None"] = relationship(foreign_keys=[away_franchise_id])
    player_statistics: Mapped[list["PlayerMatchStatistics"]] = relationship(
        back_populates="match",
        cascade="all, delete-orphan",
    )


class PlayerMatchStatistics(TimestampMixin, Base):
    """Per-match performance metrics for a player."""

    __tablename__ = "player_match_statistics"
    __table_args__ = (
        UniqueConstraint("match_id", "player_id", name="uq_player_match_statistics_match_player"),
        CheckConstraint("runs IS NULL OR runs >= 0", name="non_negative_match_runs"),
        CheckConstraint("balls_faced IS NULL OR balls_faced >= 0", name="non_negative_balls_faced"),
        CheckConstraint("fours IS NULL OR fours >= 0", name="non_negative_fours"),
        CheckConstraint("sixes IS NULL OR sixes >= 0", name="non_negative_sixes"),
        CheckConstraint("wickets IS NULL OR wickets >= 0", name="non_negative_match_wickets"),
        CheckConstraint(
            "overs_bowled IS NULL OR overs_bowled >= 0",
            name="non_negative_overs_bowled",
        ),
        CheckConstraint(
            "runs_conceded IS NULL OR runs_conceded >= 0",
            name="non_negative_runs_conceded",
        ),
        CheckConstraint("catches IS NULL OR catches >= 0", name="non_negative_match_catches"),
        CheckConstraint("run_outs IS NULL OR run_outs >= 0", name="non_negative_run_outs"),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_match_stats_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    match_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("matches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("players.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    balls_faced: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sixes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wickets: Mapped[int | None] = mapped_column(Integer, nullable=True)
    overs_bowled: Mapped[Decimal | None] = mapped_column(Numeric(4, 1), nullable=True)
    runs_conceded: Mapped[int | None] = mapped_column(Integer, nullable=True)
    catches: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_outs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    statistics_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    match: Mapped["Match"] = relationship(back_populates="player_statistics")
    player: Mapped["Player"] = relationship(back_populates="match_statistics")
    franchise: Mapped["Franchise | None"] = relationship()


class PlayerSeasonStatistics(TimestampMixin, Base):
    """Verified aggregated season performance stored separately from match records."""

    __tablename__ = "player_season_statistics"
    __table_args__ = (
        UniqueConstraint(
            "player_id",
            "season_id",
            name="uq_player_season_statistics_player_season",
        ),
        CheckConstraint(
            "matches_played IS NULL OR matches_played >= 0",
            name="non_negative_matches_played",
        ),
        CheckConstraint("innings IS NULL OR innings >= 0", name="non_negative_innings"),
        CheckConstraint("runs IS NULL OR runs >= 0", name="non_negative_season_runs"),
        CheckConstraint("fifties IS NULL OR fifties >= 0", name="non_negative_fifties"),
        CheckConstraint("hundreds IS NULL OR hundreds >= 0", name="non_negative_hundreds"),
        CheckConstraint("wickets IS NULL OR wickets >= 0", name="non_negative_season_wickets"),
        CheckConstraint("catches IS NULL OR catches >= 0", name="non_negative_season_catches"),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_season_stats_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("players.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    season_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    matches_played: Mapped[int | None] = mapped_column(Integer, nullable=True)
    innings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    batting_average: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    strike_rate: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    fifties: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hundreds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    wickets: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bowling_average: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    economy_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    best_bowling_figures: Mapped[str | None] = mapped_column(String(16), nullable=True)
    catches: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    player: Mapped["Player"] = relationship(back_populates="season_statistics")
    season: Mapped["Season"] = relationship(back_populates="player_season_statistics")
