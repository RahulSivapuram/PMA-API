"""remove meter name and serial

Revision ID: c0efa853ac86
Revises: a6079eaadcf5
Create Date: 2026-12-16 02:02:51.254955

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c0efa853ac86'
down_revision: Union[str, Sequence[str], None] = 'a6079eaadcf5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
