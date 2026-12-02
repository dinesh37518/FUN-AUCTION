"""phase_6_8_v2_scoring_profile_and_room_pinning

Revision ID: d8e3f21b9a04
Revises: c7b2e19a4f10
Create Date: 2026-12-02 09:00:00.000000

"""

from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "d8e3f21b9a04"
down_revision: Union[str, Sequence[str], None] = "c7b2e19a4f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

V1_PROFILE_ID = str(uuid.UUID("66000000-0000-4000-8000-000000000001"))
V2_PROFILE_ID = str(uuid.UUID("66000000-0000-4000-8000-000000000002"))
BALANCED_WEIGHTS_JSON = (
    '{"squad_composition": 20, "batting_strength": 15, "bowling_strength": 20, '
    '"all_rounder_balance": 10, "wicketkeeper_coverage": 5, "overseas_balance": 10, '
    '"squad_depth": 10, "purse_utilization": 10}'
)


def upgrade() -> None:
    """Register default_balanced_ipl_v2 as default for new rooms and pin existing rooms to V1."""
    op.add_column(
        "simulation_room_configs",
        sa.Column("scoring_profile_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        op.f("ix_simulation_room_configs_scoring_profile_id"),
        "simulation_room_configs",
        ["scoring_profile_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_simulation_room_configs_scoring_profile_id_auction_scoring_profiles"),
        "simulation_room_configs",
        "auction_scoring_profiles",
        ["scoring_profile_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # Ensure V1 exists immutably, deactivate active flag cleanly before activating V2.
    op.execute(
        f"""
        INSERT INTO auction_scoring_profiles (
            id, profile_name, version, scoring_weights, active, description
        ) VALUES (
            '{V1_PROFILE_ID}',
            'default_balanced_ipl_v1',
            1,
            '{BALANCED_WEIGHTS_JSON}'::jsonb,
            false,
            'Default versioned IPL Auction Arena scoring weights totaling 100 points.'
        )
        ON CONFLICT (profile_name, version) DO NOTHING;
        """
    )
    op.execute("UPDATE auction_scoring_profiles SET active = false WHERE active = true;")
    op.execute(
        f"""
        INSERT INTO auction_scoring_profiles (
            id, profile_name, version, scoring_weights, active, description
        ) VALUES (
            '{V2_PROFILE_ID}',
            'default_balanced_ipl_v2',
            2,
            '{BALANCED_WEIGHTS_JSON}'::jsonb,
            true,
            'Calibrated Phase 6.8 IPL scoring profile with 0.55 stats prior, conservative 0.30 unknown-role allocation, explicit evidence disclosures, and empty-squad AI short-circuit.'
        )
        ON CONFLICT (profile_name, version) DO UPDATE SET active = true;
        """
    )

    # Pin all pre-existing rooms to V1 so historical and in-flight rooms keep V1 semantics.
    op.execute(
        f"""
        UPDATE simulation_room_configs
        SET scoring_profile_id = '{V1_PROFILE_ID}'
        WHERE scoring_profile_id IS NULL;
        """
    )


def downgrade() -> None:
    """Safely restore V1 as active default without deleting completed V1 or V2 analysis runs."""
    op.drop_constraint(
        op.f("fk_simulation_room_configs_scoring_profile_id_auction_scoring_profiles"),
        "simulation_room_configs",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_simulation_room_configs_scoring_profile_id"),
        table_name="simulation_room_configs",
    )
    op.drop_column("simulation_room_configs", "scoring_profile_id")

    # Restore V1 active while preserving V2 scoring_profile whenever historical V2 runs exist.
    op.execute("UPDATE auction_scoring_profiles SET active = false WHERE active = true;")
    op.execute(f"UPDATE auction_scoring_profiles SET active = true WHERE id = '{V1_PROFILE_ID}';")
    op.execute(
        f"""
        DELETE FROM auction_scoring_profiles
        WHERE id = '{V2_PROFILE_ID}'
          AND NOT EXISTS (
              SELECT 1 FROM auction_analysis_runs WHERE scoring_profile_id = '{V2_PROFILE_ID}'
          );
        """
    )
