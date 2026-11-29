"""phase 3.1 published rule immutability and ledger constraints

Revision ID: 4a28ee5fca56
Revises: 0b2dc86842c9
Create Date: 2026-11-26 21:47:16.312605

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4a28ee5fca56'
down_revision: Union[str, Sequence[str], None] = '0b2dc86842c9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema with published RuleProfile immutability and ledger constraints."""
    op.execute(
        """
        UPDATE rule_profiles
        SET published_at = COALESCE(published_at, created_at),
            config_json = CASE
                WHEN is_simulation_preset IS TRUE
                THEN config_json || '{"applies_as_historical_official_for_all_mode_years": false}'::jsonb
                ELSE config_json
            END
        WHERE status = 'published';
        """
    )

    op.alter_column(
        'franchise_purse_ledger',
        'idempotency_key',
        existing_type=sa.VARCHAR(length=120),
        nullable=False,
    )
    op.create_index(
        'uq_ledger_single_initial_credit',
        'franchise_purse_ledger',
        ['franchise_state_id'],
        unique=True,
        postgresql_where=sa.text("entry_type = 'INITIAL_PURSE_CREDIT'"),
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_published_rule_profile_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            IF OLD.status = 'published' THEN
                RAISE EXCEPTION 'Published rule_profiles are immutable and cannot be updated or deleted';
            END IF;
            RETURN COALESCE(NEW, OLD);
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_rule_profile_published_immutable
        BEFORE UPDATE OR DELETE ON rule_profiles
        FOR EACH ROW
        EXECUTE FUNCTION prevent_published_rule_profile_mutation();

        CREATE OR REPLACE FUNCTION prevent_published_retention_slab_mutation()
        RETURNS TRIGGER AS $$
        DECLARE
            target_profile_id UUID;
            profile_status VARCHAR(32);
        BEGIN
            target_profile_id := COALESCE(NEW.rule_profile_id, OLD.rule_profile_id);
            SELECT status INTO profile_status FROM rule_profiles WHERE id = target_profile_id;
            IF profile_status = 'published' THEN
                RAISE EXCEPTION 'Retention slabs of a published rule_profile are immutable';
            END IF;
            RETURN COALESCE(NEW, OLD);
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_retention_slab_published_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON retention_slabs
        FOR EACH ROW
        EXECUTE FUNCTION prevent_published_retention_slab_mutation();
        """
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP TRIGGER IF EXISTS trg_retention_slab_published_immutable ON retention_slabs;")
    op.execute("DROP FUNCTION IF EXISTS prevent_published_retention_slab_mutation();")
    op.execute("DROP TRIGGER IF EXISTS trg_rule_profile_published_immutable ON rule_profiles;")
    op.execute("DROP FUNCTION IF EXISTS prevent_published_rule_profile_mutation();")
    op.drop_index(
        'uq_ledger_single_initial_credit',
        table_name='franchise_purse_ledger',
        postgresql_where=sa.text("entry_type = 'INITIAL_PURSE_CREDIT'"),
    )
    op.alter_column(
        'franchise_purse_ledger',
        'idempotency_key',
        existing_type=sa.VARCHAR(length=120),
        nullable=True,
    )
