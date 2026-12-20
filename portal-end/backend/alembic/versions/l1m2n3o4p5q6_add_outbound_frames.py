"""add durable outbound BLE frame queue

Revision ID: l1m2n3o4p5q6
Revises: k1l2m3n4o5p6
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "l1m2n3o4p5q6"
down_revision: Union[str, Sequence[str], None] = "k1l2m3n4o5p6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    # create_all() in the app lifespan may already have created the table on a
    # DB that has not yet been stamped at this revision; keep it idempotent.
    if _has_table("outbound_frames"):
        return
    op.create_table(
        "outbound_frames",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("frame", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_outbound_frames_created_at",
        "outbound_frames",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    if not _has_table("outbound_frames"):
        return
    op.drop_index(
        "ix_outbound_frames_created_at", table_name="outbound_frames"
    )
    op.drop_table("outbound_frames")
