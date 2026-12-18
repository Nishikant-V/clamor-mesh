"""add downlink voice transport

Revision ID: j0k1l2m3n4o5
Revises: i9j0k1l2m3n4
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "j0k1l2m3n4o5"
down_revision: Union[str, Sequence[str], None] = "i9j0k1l2m3n4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("transport", sa.String(length=8), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "transport")
