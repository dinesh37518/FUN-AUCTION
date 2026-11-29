from datetime import date
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.auction import AuctionPlayerEntry
    from app.models.era import Season
    from app.models.franchise import Franchise
    from app.models.match import PlayerMatchStatistics, PlayerSeasonStatistics


class Player(TimestampMixin, Base):
    """Persistent canonical player identity across all IPL seasons."""

    __tablename__ = "players"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    nationality_code: Mapped[str | None] = mapped_column(String(8), nullable=True, index=True)
    primary_identity_reference: Mapped[str | None] = mapped_column(
        String(120),
        unique=True,
        nullable=True,
        index=True,
    )

    player_seasons: Mapped[list["PlayerSeason"]] = relationship(
        back_populates="player",
        cascade="all, delete-orphan",
    )
    auction_entries: Mapped[list["AuctionPlayerEntry"]] = relationship(
        back_populates="player",
        cascade="all, delete-orphan",
    )
    team_history: Mapped[list["PlayerTeamHistory"]] = relationship(
        back_populates="player",
        cascade="all, delete-orphan",
    )
    match_statistics: Mapped[list["PlayerMatchStatistics"]] = relationship(
        back_populates="player",
        cascade="all, delete-orphan",
    )
    season_statistics: Mapped[list["PlayerSeasonStatistics"]] = relationship(
        back_populates="player",
        cascade="all, delete-orphan",
    )


class PlayerSeason(TimestampMixin, Base):
    """Season-scoped player attributes, eligibility, and snapshot metadata."""

    __tablename__ = "player_seasons"
    __table_args__ = (
        UniqueConstraint("player_id", "season_id", name="uq_player_seasons_player_season"),
        CheckConstraint(
            "role IN ('batter', 'bowler', 'all_rounder', 'wicket_keeper', 'unknown')",
            name="valid_player_role",
        ),
        CheckConstraint(
            "eligibility_status IN ('eligible', 'retained', 'replacement', 'injured', 'withdrawn', 'pending_verification', 'unknown')",
            name="valid_eligibility_status",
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
    role: Mapped[str] = mapped_column(String(32), nullable=False, server_default="unknown", index=True)
    batting_style: Mapped[str | None] = mapped_column(String(40), nullable=True)
    bowling_style: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_overseas: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_capped: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    season_team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    eligibility_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="unknown",
    )
    statistics_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )

    player: Mapped["Player"] = relationship(back_populates="player_seasons")
    season: Mapped["Season"] = relationship(back_populates="player_seasons")
    season_team: Mapped["Franchise | None"] = relationship()
    auction_entries: Mapped[list["AuctionPlayerEntry"]] = relationship(
        back_populates="player_season"
    )


class PlayerTeamHistory(TimestampMixin, Base):
    """Historical association between a player, season, and franchise."""

    __tablename__ = "player_team_history"
    __table_args__ = (
        UniqueConstraint(
            "player_id",
            "season_id",
            "franchise_id",
            "association_type",
            name="uq_player_team_history_player_season_franchise_assoc",
        ),
        CheckConstraint(
            "association_type IN ('auction_bought', 'retained', 'traded_in', 'traded_out', 'replacement', 'squad_member', 'match_appearance', 'unknown')",
            name="valid_association_type",
        ),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_team_history_source_status",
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
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    association_type: Mapped[str] = mapped_column(String(32), nullable=False)
    valid_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    player: Mapped["Player"] = relationship(back_populates="team_history")
    season: Mapped["Season"] = relationship(back_populates="player_team_history")
    franchise: Mapped["Franchise"] = relationship()
