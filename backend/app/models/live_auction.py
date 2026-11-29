from datetime import datetime
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.auction import AuctionPlayerEntry
    from app.models.franchise import Franchise
    from app.models.player import Player
    from app.models.rules import SimulationFranchiseState, SimulationRoomConfig


class SimulationRoomEvent(Base):
    """Immutable audit log of room state transitions and live auction lifecycle events."""

    __tablename__ = "simulation_room_events"
    __table_args__ = (
        UniqueConstraint(
            "room_config_id",
            "sequence_number",
            name="uq_sim_room_events_room_sequence",
        ),
        CheckConstraint(
            "sequence_number >= 1",
            name="positive_room_event_sequence_number",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    from_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actor_id: Mapped[str] = mapped_column(String(120), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="room_events")
    outbox_entry: Mapped["SimulationEventOutbox | None"] = relationship(
        back_populates="event",
        uselist=False,
        cascade="all, delete-orphan",
    )


class SimulationAuctionLot(TimestampMixin, Base):
    """Simulation auction lot with persisted server timer, bid tracking, and single finality."""

    __tablename__ = "simulation_auction_lots"
    __table_args__ = (
        UniqueConstraint("room_config_id", "player_id", name="uq_sim_auction_lots_room_player"),
        UniqueConstraint(
            "room_config_id",
            "sequence_number",
            name="uq_sim_auction_lots_room_sequence",
        ),
        Index(
            "uq_sim_auction_lots_single_active",
            "room_config_id",
            unique=True,
            postgresql_where=text("lot_status IN ('OPEN', 'PAUSED')"),
        ),
        CheckConstraint("sequence_number >= 1", name="positive_lot_sequence_number"),
        CheckConstraint("base_price_inr >= 0", name="non_negative_lot_base_price"),
        CheckConstraint(
            "current_highest_bid_inr IS NULL OR current_highest_bid_inr >= base_price_inr",
            name="highest_bid_gte_base_price",
        ),
        CheckConstraint("bid_count >= 0", name="non_negative_lot_bid_count"),
        CheckConstraint(
            "sold_price_inr IS NULL OR sold_price_inr >= base_price_inr",
            name="non_negative_lot_sold_price",
        ),
        CheckConstraint(
            "paused_remaining_ms IS NULL OR paused_remaining_ms >= 0",
            name="non_negative_lot_paused_remaining_ms",
        ),
        CheckConstraint(
            "lot_status IN ('PENDING', 'OPEN', 'PAUSED', 'SOLD', 'UNSOLD', 'WITHDRAWN')",
            name="valid_sim_lot_status",
        ),
        CheckConstraint(
            "pool_origin IN ('historical_mode_pool', 'custom_simulation')",
            name="valid_sim_lot_pool_origin",
        ),
        CheckConstraint(
            "(lot_status != 'SOLD') OR (sold_price_inr IS NOT NULL AND winning_franchise_id IS NOT NULL)",
            name="sold_lot_requires_winner_and_price",
        ),
        CheckConstraint(
            "(lot_status != 'UNSOLD') OR (sold_price_inr IS NULL AND winning_franchise_id IS NULL)",
            name="unsold_lot_has_no_winner_or_price",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("players.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    source_auction_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_player_entries.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    pool_origin: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="historical_mode_pool",
    )
    is_overseas: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    player_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    base_price_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    current_highest_bid_inr: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    current_highest_franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
    )
    lot_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default="PENDING",
        index=True,
    )
    bid_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    sold_price_inr: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    winning_franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
    )
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timer_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    paused_remaining_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="auction_lots")
    player: Mapped["Player"] = relationship()
    source_auction_entry: Mapped["AuctionPlayerEntry | None"] = relationship()
    current_highest_franchise: Mapped["Franchise | None"] = relationship(
        foreign_keys=[current_highest_franchise_id]
    )
    winning_franchise: Mapped["Franchise | None"] = relationship(
        foreign_keys=[winning_franchise_id]
    )
    bids: Mapped[list["SimulationBid"]] = relationship(
        back_populates="lot",
        cascade="all, delete-orphan",
        order_by="SimulationBid.created_at.asc()",
    )


class SimulationBid(Base):
    """Append-only simulation bid history tracking accepted and rejected bid attempts."""

    __tablename__ = "simulation_bids"
    __table_args__ = (
        CheckConstraint("bid_amount_inr >= 0", name="non_negative_bid_amount_inr"),
        CheckConstraint(
            "bid_status IN ('ACCEPTED', 'REJECTED')",
            name="valid_sim_bid_status",
        ),
        Index(
            "uq_sim_bids_lot_sequence_accepted",
            "lot_id",
            "sequence_in_lot",
            unique=True,
            postgresql_where=text("bid_status = 'ACCEPTED'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    lot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_auction_lots.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    franchise_state_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_franchise_states.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    bid_amount_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sequence_in_lot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bid_status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_id: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(
        String(120),
        unique=True,
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="bids")
    lot: Mapped["SimulationAuctionLot"] = relationship(back_populates="bids")
    franchise: Mapped["Franchise"] = relationship()
    franchise_state: Mapped["SimulationFranchiseState"] = relationship()


class SimulationRoomMembership(TimestampMixin, Base):
    """Authorized user membership, role, and optional franchise binding for simulation rooms."""

    __tablename__ = "simulation_room_memberships"
    __table_args__ = (
        UniqueConstraint("room_config_id", "user_id", name="uq_sim_room_memberships_room_user"),
        CheckConstraint(
            "member_role IN ('controller', 'participant', 'viewer')",
            name="valid_sim_room_member_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    member_role: Mapped[str] = mapped_column(String(24), nullable=False)
    franchise_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    invited_by: Mapped[str | None] = mapped_column(String(120), nullable=True)

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="memberships")
    franchise: Mapped["Franchise | None"] = relationship()


class SimulationLotGenerationReceipt(Base):
    """Idempotency receipt storing request fingerprint and generated lot IDs per room."""

    __tablename__ = "simulation_room_lot_gen_receipts"
    __table_args__ = (
        UniqueConstraint(
            "room_config_id",
            "idempotency_key",
            name="uq_sim_lot_gen_receipts_room_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_lot_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="lot_gen_receipts")


class SimulationEventOutbox(Base):
    """Transactional outbox ensuring at-least-once Redis publication for committed room events."""

    __tablename__ = "simulation_event_outbox"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_sim_event_outbox_event_id"),
        CheckConstraint("attempts >= 0", name="non_negative_outbox_attempts"),
        CheckConstraint("sequence_number >= 1", name="positive_outbox_sequence_number"),
        CheckConstraint(
            "status IN ('PENDING', 'DELIVERED')",
            name="valid_sim_event_outbox_status",
        ),
        Index(
            "ix_sim_event_outbox_pending_schedule",
            "status",
            "next_attempt_at",
            "room_config_id",
            "sequence_number",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    event: Mapped["SimulationRoomEvent"] = relationship(back_populates="outbox_entry")
    room_config: Mapped["SimulationRoomConfig"] = relationship()
