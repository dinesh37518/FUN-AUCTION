"""rename_firey_mode_to_fiery

Revision ID: 86936f04e786
Revises: f085a04cd9f7
Create Date: 2026-11-26 20:37:43.823871

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '86936f04e786'
down_revision: Union[str, Sequence[str], None] = 'f085a04cd9f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Rename existing firey mode record to fiery in-place, preserving PK and FKs."""
    op.execute(
        """
        UPDATE auction_modes
        SET code = 'fiery',
            display_name = 'Fiery Mode',
            updated_at = NOW()
        WHERE code = 'firey'
          AND NOT EXISTS (
              SELECT 1 FROM auction_modes WHERE code = 'fiery'
          )
        """
    )


def downgrade() -> None:
    """Revert fiery mode record back to legacy firey identifier in-place."""
    op.execute(
        """
        UPDATE auction_modes
        SET code = 'firey',
            display_name = 'Firey Mode',
            updated_at = NOW()
        WHERE code = 'fiery'
          AND NOT EXISTS (
              SELECT 1 FROM auction_modes WHERE code = 'firey'
          )
        """
    )
