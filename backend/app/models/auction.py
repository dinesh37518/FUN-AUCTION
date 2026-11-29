from datetime import date
from decimal import Decimal
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.era import Season
    from app.models.franchise import Franchise
    from app.models.governance import DataSource
    from app.models.player import Player, PlayerSeason


class AuctionEvent(TimestampMixin, Base):
    """Historical or planned auction event associated with a season."""

    __tablename__ = "auction_events"
    __table_args__ = (
        UniqueConstraint("season_id", "event_name", name="uq_auction_events_season_name"),
        CheckConstraint(
            "auction_year >= 2008 AND auction_year <= 2100",
            name="valid_auction_year",
        ),
        CheckConstraint(
            "event_type IN ('inaugural_auction', 'mega_auction', 'mini_auction', 'special_auction', 'provisional', 'unknown')",
            name="valid_auction_event_type",
        ),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_auction_event_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    season_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    auction_year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    event_name: Mapped[str] = mapped_column(String(150), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default="unknown")
    auction_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    season: Mapped["Season"] = relationship(back_populates="auction_events")
    source: Mapped["DataSource | None"] = relationship()
    player_entries: Mapped[list["AuctionPlayerEntry"]] = relationship(
        back_populates="auction_event",
        cascade="all, delete-orphan",
    )


class AuctionPlayerEntry(TimestampMixin, Base):
    """Player registration and outcome within a specific auction event."""

    __tablename__ = "auction_player_entries"
    __table_args__ = (
        UniqueConstraint(
            "auction_event_id",
            "player_id",
            name="uq_auction_player_entries_event_player",
        ),
        CheckConstraint(
            "auction_status IN ('SOLD', 'UNSOLD', 'WITHDRAWN', 'NOT_SOLD', 'UNKNOWN')",
            name="valid_auction_status",
        ),
        CheckConstraint(
            "base_price_inr IS NULL OR base_price_inr >= 0",
            name="non_negative_auction_base_price",
        ),
        CheckConstraint(
            "final_price_inr IS NULL OR final_price_inr >= 0",
            name="non_negative_auction_final_price",
        ),
        CheckConstraint(
            "sequence_number IS NULL OR sequence_number >= 1",
            name="positive_auction_sequence_number",
        ),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_auction_entry_source_status",
        ),
        CheckConstraint(
            "transaction_type IN ('auction_purchase', 'rtm_purchase', 'auction_unsold', 'auction_withdrawn', 'retained', 'traded', 'replacement_signing', 'other_movement', 'unknown')",
            name="valid_auction_transaction_type",
        ),
        CheckConstraint(
            "NOT (auction_status = 'SOLD' AND transaction_type IN ('retained', 'traded', 'replacement_signing', 'other_movement'))",
            name="sold_requires_auction_transaction",
        ),
        CheckConstraint(
            "original_currency IS NULL OR original_currency IN ('INR', 'USD')",
            name="valid_original_currency",
        ),
        CheckConstraint(
            "original_price_unit IS NULL OR original_price_unit IN ('INR', 'INR_LAKHS', 'INR_CRORES', 'USD', 'USD_THOUSANDS')",
            name="valid_original_price_unit",
        ),
        CheckConstraint(
            "original_base_price IS NULL OR original_base_price >= 0",
            name="non_negative_original_base_price",
        ),
        CheckConstraint(
            "original_final_price IS NULL OR original_final_price >= 0",
            name="non_negative_original_final_price",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    auction_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_events.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("players.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_season_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("player_seasons.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    registration_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    player_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    base_price_inr: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    auction_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNKNOWN",
        index=True,
    )
    final_price_inr: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    winning_franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    sequence_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    transaction_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="unknown",
        index=True,
    )
    original_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    original_price_unit: Mapped[str | None] = mapped_column(String(24), nullable=True)
    original_base_price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    original_final_price: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    auction_event: Mapped["AuctionEvent"] = relationship(back_populates="player_entries")
    player: Mapped["Player"] = relationship(back_populates="auction_entries")
    player_season: Mapped["PlayerSeason | None"] = relationship(back_populates="auction_entries")
    winning_franchise: Mapped["Franchise | None"] = relationship()
    source: Mapped["DataSource | None"] = relationship()
