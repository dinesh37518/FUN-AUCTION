"""phase_6_6_auction_analysis_and_scoring

Revision ID: c7b2e19a4f10
Revises: a4c8d12e90f3
Create Date: 2026-11-27 15:10:00.000000

"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "c7b2e19a4f10"
down_revision: Union[str, Sequence[str], None] = "a4c8d12e90f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create persistent scoring profile, analysis run, and per-franchise analysis tables."""
    op.create_table(
        "auction_scoring_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("profile_name", sa.String(length=80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("scoring_weights", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("version >= 1", name="positive_scoring_profile_version"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auction_scoring_profiles")),
        sa.UniqueConstraint("profile_name", "version", name="uq_scoring_profiles_name_version"),
    )
    op.create_index(
        op.f("ix_auction_scoring_profiles_active"),
        "auction_scoring_profiles",
        ["active"],
        unique=False,
    )
    op.create_index(
        "uq_auction_scoring_profile_single_active",
        "auction_scoring_profiles",
        ["active"],
        unique=True,
        postgresql_where=sa.text("active = true"),
    )

    op.create_table(
        "auction_analysis_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("room_config_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scoring_profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trigger_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("scoring_profile_version", sa.Integer(), nullable=False),
        sa.Column("analysis_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column("ai_overall_status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column(
            "tie_breaker_policy",
            sa.String(length=160),
            server_default="deterministic_score_desc,rule_compliant_desc,core_balance_desc,remaining_purse_desc,shared_rank_on_tie",
            nullable=False,
        ),
        sa.Column("triggered_by_actor_id", sa.String(length=120), nullable=True),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("analysis_version >= 1", name="positive_analysis_version"),
        sa.CheckConstraint(
            "scoring_profile_version >= 1", name="positive_analysis_scoring_version"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED')",
            name="valid_analysis_run_status",
        ),
        sa.CheckConstraint(
            "ai_overall_status IN ('PENDING', 'COMPLETED', 'PARTIAL', 'UNAVAILABLE', 'FAILED')",
            name="valid_analysis_ai_overall_status",
        ),
        sa.ForeignKeyConstraint(
            ["room_config_id"],
            ["simulation_room_configs.id"],
            name=op.f("fk_auction_analysis_runs_room_config_id_simulation_room_configs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["scoring_profile_id"],
            ["auction_scoring_profiles.id"],
            name=op.f("fk_auction_analysis_runs_scoring_profile_id_auction_scoring_profiles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["trigger_event_id"],
            ["simulation_room_events.id"],
            name=op.f("fk_auction_analysis_runs_trigger_event_id_simulation_room_events"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auction_analysis_runs")),
        sa.UniqueConstraint("idempotency_key", name="uq_analysis_runs_idempotency_key"),
        sa.UniqueConstraint(
            "room_config_id",
            "analysis_version",
            name="uq_analysis_runs_room_version",
        ),
        sa.UniqueConstraint("trigger_event_id", name="uq_analysis_runs_trigger_event"),
    )
    op.create_index(
        op.f("ix_auction_analysis_runs_room_config_id"),
        "auction_analysis_runs",
        ["room_config_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_auction_analysis_runs_scoring_profile_id"),
        "auction_analysis_runs",
        ["scoring_profile_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_auction_analysis_runs_status"),
        "auction_analysis_runs",
        ["status"],
        unique=False,
    )
    op.create_index(
        "uq_analysis_runs_single_inflight_room",
        "auction_analysis_runs",
        ["room_config_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'PROCESSING')"),
    )

    op.create_table(
        "auction_franchise_analyses",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("analysis_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("room_config_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("franchise_state_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("franchise_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("deterministic_score", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("final_rank", sa.Integer(), nullable=False),
        sa.Column("is_tied", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("tie_breaker_tuple", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("category_scores", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("data_coverage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "scoring_inputs_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("ai_analysis_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("ai_status", sa.String(length=24), server_default="PENDING", nullable=False),
        sa.Column("ai_model", sa.String(length=64), nullable=True),
        sa.Column("ai_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "deterministic_score >= 0 AND deterministic_score <= 100",
            name="valid_deterministic_score_range",
        ),
        sa.CheckConstraint("final_rank >= 1", name="positive_franchise_final_rank"),
        sa.CheckConstraint(
            "ai_status IN ('PENDING', 'COMPLETED', 'UNAVAILABLE', 'FAILED')",
            name="valid_franchise_ai_status",
        ),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["auction_analysis_runs.id"],
            name=op.f("fk_auction_franchise_analyses_analysis_run_id_auction_analysis_runs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["franchise_id"],
            ["franchises.id"],
            name=op.f("fk_auction_franchise_analyses_franchise_id_franchises"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["franchise_state_id"],
            ["simulation_franchise_states.id"],
            name=op.f(
                "fk_auction_franchise_analyses_franchise_state_id_simulation_franchise_states"
            ),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_config_id"],
            ["simulation_room_configs.id"],
            name=op.f("fk_auction_franchise_analyses_room_config_id_simulation_room_configs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auction_franchise_analyses")),
        sa.UniqueConstraint(
            "analysis_run_id",
            "franchise_id",
            name="uq_franchise_analyses_run_franchise",
        ),
    )
    op.create_index(
        op.f("ix_auction_franchise_analyses_analysis_run_id"),
        "auction_franchise_analyses",
        ["analysis_run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_auction_franchise_analyses_franchise_id"),
        "auction_franchise_analyses",
        ["franchise_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_auction_franchise_analyses_franchise_state_id"),
        "auction_franchise_analyses",
        ["franchise_state_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_auction_franchise_analyses_room_config_id"),
        "auction_franchise_analyses",
        ["room_config_id"],
        unique=False,
    )

    default_profile_id = str(uuid.UUID("66000000-0000-4000-8000-000000000001"))
    op.execute(
        f"""
        INSERT INTO auction_scoring_profiles (
            id, profile_name, version, scoring_weights, active, description
        ) VALUES (
            '{default_profile_id}',
            'default_balanced_ipl_v1',
            1,
            '{{"squad_composition": 20, "batting_strength": 15, "bowling_strength": 20, "all_rounder_balance": 10, "wicketkeeper_coverage": 5, "overseas_balance": 10, "squad_depth": 10, "purse_utilization": 10}}'::jsonb,
            true,
            'Default versioned IPL Auction Arena scoring weights totaling 100 points.'
        )
        ON CONFLICT (profile_name, version) DO NOTHING;
        """
    )


def downgrade() -> None:
    """Drop Phase 6.6 auction analysis tables safely."""
    op.drop_index(
        op.f("ix_auction_franchise_analyses_room_config_id"),
        table_name="auction_franchise_analyses",
    )
    op.drop_index(
        op.f("ix_auction_franchise_analyses_franchise_state_id"),
        table_name="auction_franchise_analyses",
    )
    op.drop_index(
        op.f("ix_auction_franchise_analyses_franchise_id"),
        table_name="auction_franchise_analyses",
    )
    op.drop_index(
        op.f("ix_auction_franchise_analyses_analysis_run_id"),
        table_name="auction_franchise_analyses",
    )
    op.drop_table("auction_franchise_analyses")

    op.drop_index("uq_analysis_runs_single_inflight_room", table_name="auction_analysis_runs")
    op.drop_index(op.f("ix_auction_analysis_runs_status"), table_name="auction_analysis_runs")
    op.drop_index(
        op.f("ix_auction_analysis_runs_scoring_profile_id"), table_name="auction_analysis_runs"
    )
    op.drop_index(
        op.f("ix_auction_analysis_runs_room_config_id"), table_name="auction_analysis_runs"
    )
    op.drop_table("auction_analysis_runs")

    op.drop_index(
        "uq_auction_scoring_profile_single_active", table_name="auction_scoring_profiles"
    )
    op.drop_index(op.f("ix_auction_scoring_profiles_active"), table_name="auction_scoring_profiles")
    op.drop_table("auction_scoring_profiles")
