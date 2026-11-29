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
    from app.models.franchise import Franchise


class AuctionMode(TimestampMixin, Base):
    """Simulation auction mode configuration (Vintage 2008-2017, Fiery 2018-2027)."""

    __tablename__ = "auction_modes"
    __table_args__ = (
        CheckConstraint("pool_start_year >= 2008", name="valid_mode_start_year"),
        CheckConstraint(
            "pool_end_year >= pool_start_year AND pool_end_year <= 2100",
            name="valid_mode_year_range",
        ),
        CheckConstraint(
            "status IN ('active', 'provisional', 'inactive', 'archived')",
            name="valid_mode_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    pool_start_year: Mapped[int] = mapped_column(Integer, nullable=False)
    pool_end_year: Mapped[int] = mapped_column(Integer, nullable=False)
    eligibility_rule: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        server_default="auction_registered_in_range",
    )
    includes_provisional_2027: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")

    mode_franchises: Mapped[list["AuctionModeFranchise"]] = relationship(
        back_populates="mode",
        cascade="all, delete-orphan",
    )


class AuctionModeFranchise(TimestampMixin, Base):
    """Selectable simulation franchises configured for a given auction mode."""

    __tablename__ = "auction_mode_franchises"
    __table_args__ = (
        UniqueConstraint("mode_id", "franchise_id", name="uq_auction_mode_franchises_mode_fran"),
        UniqueConstraint("mode_id", "display_order", name="uq_auction_mode_franchises_mode_order"),
        CheckConstraint("display_order >= 1", name="positive_mode_display_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    mode_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("auction_modes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    franchise_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("franchises.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    mode: Mapped["AuctionMode"] = relationship(back_populates="mode_franchises")
    franchise: Mapped["Franchise"] = relationship()
