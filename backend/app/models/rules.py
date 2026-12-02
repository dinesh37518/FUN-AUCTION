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
    from app.models.analysis import AuctionScoringProfile
    from app.models.franchise import Franchise
    from app.models.governance import DataSource, RuleProfile
    from app.models.live_auction import (
        SimulationAuctionLot,
        SimulationBid,
        SimulationLotGenerationReceipt,
        SimulationRoomEvent,
        SimulationRoomMembership,
    )
    from app.models.mode import AuctionMode
    from app.models.player import Player


class RetentionSlab(TimestampMixin, Base):
    """Configurable retention price slab per slot and player category under a RuleProfile."""

    __tablename__ = "retention_slabs"
    __table_args__ = (
        UniqueConstraint(
            "rule_profile_id",
            "slot_order",
            "player_category",
            name="uq_retention_slabs_profile_slot_category",
        ),
        CheckConstraint("slot_order >= 1", name="positive_slab_slot_order"),
        CheckConstraint(
            "player_category IN ('any', 'capped', 'uncapped', 'overseas', 'indian')",
            name="valid_slab_player_category",
        ),
        CheckConstraint("deduction_inr >= 0", name="non_negative_slab_deduction"),
        CheckConstraint("min_priority >= 1", name="positive_slab_min_priority"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rule_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rule_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slot_order: Mapped[int] = mapped_column(Integer, nullable=False)
    player_category: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="any",
    )
    deduction_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    min_priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")

    rule_profile: Mapped["RuleProfile"] = relationship(back_populates="retention_slabs")


class SimulationRoomConfig(TimestampMixin, Base):
    """Simulation room configuration, state machine, rule lock, and timer config."""

    __tablename__ = "simulation_room_configs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'WAITING', 'READY', 'LIVE', 'PAUSED', 'COMPLETED', 'CANCELLED')",
            name="valid_room_config_status",
        ),
        CheckConstraint("timer_duration_seconds >= 5", name="positive_timer_duration_seconds"),
        CheckConstraint("bid_reset_seconds >= 0", name="non_negative_bid_reset_seconds"),
        CheckConstraint("last_event_sequence >= 0", name="non_negative_last_event_sequence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mode_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_modes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    rule_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rule_profiles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    scoring_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_scoring_profiles.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="DRAFT",
    )
    controller_id: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        server_default="host-controller",
    )
    is_private: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    strict_completion_checks: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("true"),
    )
    cancellation_policy: Mapped[str] = mapped_column(
        String(48),
        nullable=False,
        server_default="settle_executed_withdraw_pending",
    )
    allow_provisional_rules: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    retentions_locked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    retentions_locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    rule_locked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timer_duration_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="30",
    )
    bid_reset_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="10",
    )
    bid_increment_config: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    last_event_sequence: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )

    mode: Mapped["AuctionMode"] = relationship()
    rule_profile: Mapped["RuleProfile"] = relationship()
    scoring_profile: Mapped["AuctionScoringProfile | None"] = relationship()
    franchise_states: Mapped[list["SimulationFranchiseState"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
    )
    retention_choices: Mapped[list["RetentionChoice"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
    )
    auction_lots: Mapped[list["SimulationAuctionLot"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
        order_by="SimulationAuctionLot.sequence_number.asc()",
    )
    room_events: Mapped[list["SimulationRoomEvent"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
        order_by="SimulationRoomEvent.sequence_number.asc(), SimulationRoomEvent.created_at.asc()",
    )
    bids: Mapped[list["SimulationBid"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
    )
    memberships: Mapped[list["SimulationRoomMembership"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
    )
    lot_gen_receipts: Mapped[list["SimulationLotGenerationReceipt"]] = relationship(
        back_populates="room_config",
        cascade="all, delete-orphan",
    )


class SimulationFranchiseState(TimestampMixin, Base):
    """Franchise purse, retention slot, squad size, overseas, and RTM state within a room."""

    __tablename__ = "simulation_franchise_states"
    __table_args__ = (
        UniqueConstraint(
            "room_config_id",
            "franchise_id",
            name="uq_sim_franchise_states_room_franchise",
        ),
        CheckConstraint("initial_purse_inr >= 0", name="non_negative_initial_purse"),
        CheckConstraint("remaining_purse_inr >= 0", name="non_negative_remaining_purse"),
        CheckConstraint("retentions_used >= 0", name="non_negative_retentions_used"),
        CheckConstraint("squad_size >= 0", name="non_negative_squad_size"),
        CheckConstraint("overseas_count >= 0", name="non_negative_overseas_count"),
        CheckConstraint("rtm_cards_remaining >= 0", name="non_negative_rtm_cards_remaining"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    authorized_actor_id: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        server_default="franchise-participant",
    )
    initial_purse_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_purse_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    retentions_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    squad_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    overseas_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    rtm_cards_remaining: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="franchise_states")
    franchise: Mapped["Franchise"] = relationship()
    retention_choices: Mapped[list["RetentionChoice"]] = relationship(
        back_populates="franchise_state",
        cascade="all, delete-orphan",
        order_by="RetentionChoice.slot_order.asc()",
    )
    ledger_entries: Mapped[list["FranchisePurseLedger"]] = relationship(
        back_populates="franchise_state",
        cascade="all, delete-orphan",
        order_by="FranchisePurseLedger.created_at.asc()",
    )


class RetentionChoice(TimestampMixin, Base):
    """Simulation retention choice separate from historical auction_player_entries."""

    __tablename__ = "retention_choices"
    __table_args__ = (
        UniqueConstraint("room_config_id", "player_id", name="uq_retention_choices_room_player"),
        UniqueConstraint(
            "franchise_state_id",
            "slot_order",
            name="uq_retention_choices_franchise_slot",
        ),
        CheckConstraint("slot_order >= 1", name="positive_retention_slot_order"),
        CheckConstraint("retention_priority >= 1", name="positive_retention_priority"),
        CheckConstraint(
            "player_category IN ('any', 'capped', 'uncapped', 'overseas', 'indian')",
            name="valid_retention_player_category",
        ),
        CheckConstraint("deduction_inr >= 0", name="non_negative_retention_deduction"),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_retention_source_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_state_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_franchise_states.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rule_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("rule_profiles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    scoring_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_scoring_profiles.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("players.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    slot_order: Mapped[int] = mapped_column(Integer, nullable=False)
    retention_priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    player_category: Mapped[str] = mapped_column(String(32), nullable=False, server_default="any")
    is_overseas: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    deduction_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_rtm_eligible_pool: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    room_config: Mapped["SimulationRoomConfig"] = relationship(back_populates="retention_choices")
    franchise_state: Mapped["SimulationFranchiseState"] = relationship(
        back_populates="retention_choices"
    )
    rule_profile: Mapped["RuleProfile"] = relationship()
    player: Mapped["Player"] = relationship()
    source: Mapped["DataSource | None"] = relationship()


class FranchisePurseLedger(Base):
    """Append-only immutable financial ledger recording every purse credit and retention deduction."""

    __tablename__ = "franchise_purse_ledger"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('INITIAL_PURSE_CREDIT', 'RETENTION_DEDUCTION', 'RETENTION_RELEASE_REFUND', 'ADJUSTMENT', 'AUCTION_PURCHASE')",
            name="valid_ledger_entry_type",
        ),
        CheckConstraint("balance_after_inr >= 0", name="non_negative_ledger_balance_after"),
        Index(
            "uq_ledger_single_initial_credit",
            "franchise_state_id",
            unique=True,
            postgresql_where=text("entry_type = 'INITIAL_PURSE_CREDIT'"),
        ),
        Index(
            "uq_ledger_single_auction_purchase_lot",
            "room_config_id",
            "reference_id",
            unique=True,
            postgresql_where=text("entry_type = 'AUCTION_PURCHASE'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_state_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_franchise_states.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    amount_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after_inr: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reference_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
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

    franchise_state: Mapped["SimulationFranchiseState"] = relationship(
        back_populates="ledger_entries"
    )
