from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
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
    from app.models.franchise import Franchise
    from app.models.live_auction import SimulationRoomEvent
    from app.models.rules import SimulationFranchiseState, SimulationRoomConfig


class AuctionScoringProfile(TimestampMixin, Base):
    """Versioned scoring weights profile totaling 100 points for post-auction team evaluation."""

    __tablename__ = "auction_scoring_profiles"
    __table_args__ = (
        UniqueConstraint("profile_name", "version", name="uq_scoring_profiles_name_version"),
        CheckConstraint("version >= 1", name="positive_scoring_profile_version"),
        Index(
            "uq_auction_scoring_profile_single_active",
            "active",
            unique=True,
            postgresql_where=text("active = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_name: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    scoring_weights: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
        index=True,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    analysis_runs: Mapped[list["AuctionAnalysisRun"]] = relationship(
        back_populates="scoring_profile"
    )


class AuctionAnalysisRun(TimestampMixin, Base):
    """Versioned, idempotent post-completion auction analysis execution record."""

    __tablename__ = "auction_analysis_runs"
    __table_args__ = (
        UniqueConstraint(
            "room_config_id",
            "analysis_version",
            name="uq_analysis_runs_room_version",
        ),
        UniqueConstraint("trigger_event_id", name="uq_analysis_runs_trigger_event"),
        UniqueConstraint("idempotency_key", name="uq_analysis_runs_idempotency_key"),
        CheckConstraint("analysis_version >= 1", name="positive_analysis_version"),
        CheckConstraint("scoring_profile_version >= 1", name="positive_analysis_scoring_version"),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')",
            name="valid_analysis_run_status",
        ),
        CheckConstraint(
            "ai_overall_status IN ('PENDING', 'COMPLETED', 'PARTIAL', 'UNAVAILABLE', 'FAILED')",
            name="valid_analysis_ai_overall_status",
        ),
        Index(
            "uq_analysis_runs_single_inflight_room",
            "room_config_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'PROCESSING')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    room_config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_configs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scoring_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_scoring_profiles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    trigger_event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_room_events.id", ondelete="SET NULL"),
        nullable=True,
    )
    scoring_profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    analysis_version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default="PENDING",
        index=True,
    )
    ai_overall_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default="PENDING",
    )
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    tie_breaker_policy: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
        server_default="deterministic_score_desc,rule_compliant_desc,core_balance_desc,remaining_purse_desc,shared_rank_on_tie",
    )
    triggered_by_actor_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    room_config: Mapped["SimulationRoomConfig"] = relationship()
    scoring_profile: Mapped["AuctionScoringProfile"] = relationship(back_populates="analysis_runs")
    trigger_event: Mapped["SimulationRoomEvent | None"] = relationship()
    franchise_analyses: Mapped[list["AuctionFranchiseAnalysis"]] = relationship(
        back_populates="analysis_run",
        cascade="all, delete-orphan",
        order_by="AuctionFranchiseAnalysis.final_rank.asc(), AuctionFranchiseAnalysis.deterministic_score.desc()",
    )


class AuctionFranchiseAnalysis(TimestampMixin, Base):
    """Per-franchise deterministic scorecard, rank, data coverage, and validated Gemini report."""

    __tablename__ = "auction_franchise_analyses"
    __table_args__ = (
        UniqueConstraint(
            "analysis_run_id",
            "franchise_id",
            name="uq_franchise_analyses_run_franchise",
        ),
        CheckConstraint(
            "deterministic_score >= 0 AND deterministic_score <= 100",
            name="valid_deterministic_score_range",
        ),
        CheckConstraint("final_rank >= 1", name="positive_franchise_final_rank"),
        CheckConstraint(
            "ai_status IN ('PENDING', 'COMPLETED', 'UNAVAILABLE', 'FAILED')",
            name="valid_franchise_ai_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_analysis_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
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
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    deterministic_score: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    final_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    is_tied: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    tie_breaker_tuple: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    category_scores: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    data_coverage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    scoring_inputs_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    ai_analysis_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    ai_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default="PENDING",
    )
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ai_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    analysis_run: Mapped["AuctionAnalysisRun"] = relationship(back_populates="franchise_analyses")
    room_config: Mapped["SimulationRoomConfig"] = relationship()
    franchise_state: Mapped["SimulationFranchiseState"] = relationship()
    franchise: Mapped["Franchise"] = relationship()
