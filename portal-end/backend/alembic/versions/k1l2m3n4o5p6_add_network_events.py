"""add persistent network events

Revision ID: k1l2m3n4o5p6
Revises: j0k1l2m3n4o5
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k1l2m3n4o5p6"
down_revision: Union[str, Sequence[str], None] = "j0k1l2m3n4o5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "network_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=True),
        sa.Column("message", sa.String(length=255), nullable=False),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_network_events_event_type",
        "network_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        "ix_network_events_node_id",
        "network_events",
        ["node_id"],
        unique=False,
    )
    op.create_index(
        "ix_network_events_created_at",
        "network_events",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_network_events_created_at", table_name="network_events")
    op.drop_index("ix_network_events_node_id", table_name="network_events")
    op.drop_index("ix_network_events_event_type", table_name="network_events")
    op.drop_table("network_events")
