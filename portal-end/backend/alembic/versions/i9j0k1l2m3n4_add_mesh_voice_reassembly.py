"""add durable mesh voice reassembly fields

Revision ID: i9j0k1l2m3n4
Revises: h8i9j0k1l2m3
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "i9j0k1l2m3n4"
down_revision: Union[str, Sequence[str], None] = "h8i9j0k1l2m3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("voice_messages", sa.Column("mesh_voice_id", sa.Integer(), nullable=True))
    op.add_column("voice_messages", sa.Column("expected_chunks", sa.Integer(), nullable=True))
    op.add_column("voice_messages", sa.Column("received_chunks", sa.JSON(), nullable=True))
    op.create_index("ix_voice_messages_mesh_voice_id", "voice_messages", ["mesh_voice_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_voice_messages_mesh_voice_id", table_name="voice_messages")
    op.drop_column("voice_messages", "received_chunks")
    op.drop_column("voice_messages", "expected_chunks")
    op.drop_column("voice_messages", "mesh_voice_id")
