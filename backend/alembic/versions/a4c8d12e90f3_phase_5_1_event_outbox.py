"""phase_5_1_event_outbox

Revision ID: a4c8d12e90f3
Revises: f3a91c2b84e1
Create Date: 2026-11-27 13:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "a4c8d12e90f3"
down_revision: Union[str, Sequence[str], None] = "f3a91c2b84e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create transactional simulation_event_outbox table for guaranteed Redis publication."""
    op.create_table(
        "simulation_event_outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("room_config_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sequence_number", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("attempts >= 0", name="non_negative_outbox_attempts"),
        sa.CheckConstraint("sequence_number >= 1", name="positive_outbox_sequence_number"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'DELIVERED')",
            name="valid_sim_event_outbox_status",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["simulation_room_events.id"],
            name=op.f("fk_simulation_event_outbox_event_id_simulation_room_events"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_config_id"],
            ["simulation_room_configs.id"],
            name=op.f("fk_simulation_event_outbox_room_config_id_simulation_room_configs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_simulation_event_outbox")),
        sa.UniqueConstraint("event_id", name="uq_sim_event_outbox_event_id"),
    )
    op.create_index(
        "ix_simulation_event_outbox_room_config_id",
        "simulation_event_outbox",
        ["room_config_id"],
        unique=False,
    )
    op.create_index(
        "ix_sim_event_outbox_pending_schedule",
        "simulation_event_outbox",
        ["status", "next_attempt_at", "room_config_id", "sequence_number"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )

    # Seed PENDING outbox entries for any pre-existing room events if not yet delivered.
    op.execute(
        """
        INSERT INTO simulation_event_outbox (
            id, event_id, room_config_id, sequence_number, status, attempts
        )
        SELECT id, id, room_config_id, sequence_number, 'DELIVERED', 1
        FROM simulation_room_events
        ON CONFLICT (event_id) DO NOTHING;
        """
    )


def downgrade() -> None:
    """Drop transactional outbox table and indexes."""
    op.drop_index("ix_sim_event_outbox_pending_schedule", table_name="simulation_event_outbox")
    op.drop_index("ix_simulation_event_outbox_room_config_id", table_name="simulation_event_outbox")
    op.drop_table("simulation_event_outbox")
