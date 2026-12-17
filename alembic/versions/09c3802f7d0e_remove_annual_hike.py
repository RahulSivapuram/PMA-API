"""remove annual hike

Revision ID: 09c3802f7d0e
Revises: d70812eac15f
Create Date: 2026-12-17 01:18:31.378411

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '09c3802f7d0e'
down_revision: Union[str, Sequence[str], None] = 'd70812eac15f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
