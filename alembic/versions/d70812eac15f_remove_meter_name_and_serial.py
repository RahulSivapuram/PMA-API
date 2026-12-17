"""remove meter name and serial

Revision ID: d70812eac15f
Revises: c0efa853ac86
Create Date: 2026-12-16 23:14:24.184882

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd70812eac15f'
down_revision: Union[str, Sequence[str], None] = 'c0efa853ac86'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
