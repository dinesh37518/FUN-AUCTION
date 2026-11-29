"""phase_5_room_event_sequence_ordering

Revision ID: f3a91c2b84e1
Revises: e0d52e798f75
Create Date: 2026-11-27 13:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3a91c2b84e1"
down_revision: Union[str, Sequence[str], None] = "e0d52e798f75"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add atomic monotonic per-room event sequence numbers."""
    op.add_column(
        "simulation_room_configs",
        sa.Column("last_event_sequence", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "non_negative_last_event_sequence",
        "simulation_room_configs",
        "last_event_sequence >= 0",
    )

    op.add_column(
        "simulation_room_events",
        sa.Column("sequence_number", sa.BigInteger(), nullable=True),
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT
                id,
                room_config_id,
                ROW_NUMBER() OVER (
                    PARTITION BY room_config_id
                    ORDER BY created_at ASC, id ASC
                ) AS seq
            FROM simulation_room_events
        )
        UPDATE simulation_room_events AS ev
        SET sequence_number = ranked.seq
        FROM ranked
        WHERE ev.id = ranked.id;
        """
    )
    op.execute(
        """
        UPDATE simulation_room_configs AS r
        SET last_event_sequence = COALESCE(sub.max_seq, 0)
        FROM (
            SELECT room_config_id, MAX(sequence_number) AS max_seq
            FROM simulation_room_events
            GROUP BY room_config_id
        ) AS sub
        WHERE r.id = sub.room_config_id;
        """
    )
    op.alter_column("simulation_room_events", "sequence_number", nullable=False)
    op.create_unique_constraint(
        "uq_sim_room_events_room_sequence",
        "simulation_room_events",
        ["room_config_id", "sequence_number"],
    )
    op.create_check_constraint(
        "positive_room_event_sequence_number",
        "simulation_room_events",
        "sequence_number >= 1",
    )


def downgrade() -> None:
    """Remove per-room event sequence columns and constraints."""
    op.drop_constraint(
        "positive_room_event_sequence_number",
        "simulation_room_events",
        type_="check",
    )
    op.drop_constraint(
        "uq_sim_room_events_room_sequence",
        "simulation_room_events",
        type_="unique",
    )
    op.drop_column("simulation_room_events", "sequence_number")
    op.drop_constraint(
        "non_negative_last_event_sequence",
        "simulation_room_configs",
        type_="check",
    )
    op.drop_column("simulation_room_configs", "last_event_sequence")
