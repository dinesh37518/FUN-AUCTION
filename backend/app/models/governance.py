from datetime import date, datetime
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.era import Season
    from app.models.mode import AuctionMode
    from app.models.rules import RetentionSlab


class RuleProfile(TimestampMixin, Base):
    """Versioned auction, squad, overseas, Playing XI, and retention rules profile."""

    __tablename__ = "rule_profiles"
    __table_args__ = (
        UniqueConstraint("season_id", "version", name="uq_rule_profiles_season_version"),
        CheckConstraint("version >= 1", name="positive_rule_version"),
        CheckConstraint(
            "status IN ('draft', 'provisional', 'published', 'archived')",
            name="valid_rule_profile_status",
        ),
        CheckConstraint(
            "source_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_rule_source_status",
        ),
        CheckConstraint("purse_cap_inr > 0", name="positive_purse_cap_inr"),
        CheckConstraint("min_squad_size >= 11", name="valid_min_squad_size"),
        CheckConstraint("max_squad_size >= min_squad_size", name="valid_max_squad_size"),
        CheckConstraint(
            "max_overseas_players >= 0 AND max_overseas_players <= max_squad_size",
            name="valid_max_overseas_players",
        ),
        CheckConstraint("playing_xi_size = 11", name="valid_playing_xi_size"),
        CheckConstraint(
            "max_overseas_in_xi >= 0 AND max_overseas_in_xi <= playing_xi_size",
            name="valid_max_overseas_in_xi",
        ),
        CheckConstraint("max_retentions >= 0", name="non_negative_max_retentions"),
        CheckConstraint(
            "max_capped_retentions IS NULL OR max_capped_retentions >= 0",
            name="non_negative_max_capped_retentions",
        ),
        CheckConstraint(
            "max_uncapped_retentions IS NULL OR max_uncapped_retentions >= 0",
            name="non_negative_max_uncapped_retentions",
        ),
        CheckConstraint(
            "max_overseas_retentions IS NULL OR max_overseas_retentions >= 0",
            name="non_negative_max_overseas_retentions",
        ),
        CheckConstraint("max_rtm_cards >= 0", name="non_negative_max_rtm_cards"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    season_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    mode_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_modes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        server_default="Season Ruleset",
    )
    is_simulation_preset: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    purse_cap_inr: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="1200000000",
    )
    min_squad_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="18")
    max_squad_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="25")
    max_overseas_players: Mapped[int] = mapped_column(Integer, nullable=False, server_default="8")
    playing_xi_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default="11")
    max_overseas_in_xi: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4")
    max_retentions: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    max_capped_retentions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_uncapped_retentions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_overseas_retentions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_rtm_cards: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    rtm_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("true"),
    )
    config_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    source_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    season: Mapped["Season"] = relationship(back_populates="rule_profiles")
    mode: Mapped["AuctionMode | None"] = relationship()
    source: Mapped["DataSource | None"] = relationship()
    retention_slabs: Mapped[list["RetentionSlab"]] = relationship(
        back_populates="rule_profile",
        cascade="all, delete-orphan",
        order_by="RetentionSlab.slot_order.asc()",
    )


class DataSource(TimestampMixin, Base):
    """Attribution and licensing registry for historical IPL datasets."""

    __tablename__ = "data_sources"
    __table_args__ = (
        CheckConstraint(
            "reliability_status IN ('VERIFIED', 'PARTIALLY_VERIFIED', 'UNVERIFIED', 'MISSING')",
            name="valid_reliability_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_name: Mapped[str] = mapped_column(String(150), unique=True, nullable=False, index=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    publisher: Mapped[str | None] = mapped_column(String(150), nullable=True)
    license_information: Mapped[str | None] = mapped_column(Text, nullable=True)
    access_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reliability_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="UNVERIFIED",
    )

    import_jobs: Mapped[list["DataImportJob"]] = relationship(back_populates="source")


class DataImportJob(TimestampMixin, Base):
    """Execution audit log for every historical data import run."""

    __tablename__ = "data_import_jobs"
    __table_args__ = (
        CheckConstraint(
            "import_status IN ('pending', 'running', 'completed', 'completed_with_errors', 'failed')",
            name="valid_import_status",
        ),
        CheckConstraint("records_processed >= 0", name="non_negative_records_processed"),
        CheckConstraint("records_created >= 0", name="non_negative_records_created"),
        CheckConstraint("records_updated >= 0", name="non_negative_records_updated"),
        CheckConstraint("records_rejected >= 0", name="non_negative_records_rejected"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    dataset_name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    season_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("seasons.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    import_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="pending",
        index=True,
    )
    records_processed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    records_created: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    records_updated: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    records_rejected: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_summary: Mapped[list[Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    source: Mapped["DataSource"] = relationship(back_populates="import_jobs")
    season: Mapped["Season | None"] = relationship(back_populates="import_jobs")
