"""add responders and responder assignments

Revision ID: j0k1l2m3n4o5
Revises: i9j0k1l2m3n4
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "j0k1l2m3n4o5"
down_revision: Union[str, Sequence[str], None] = "i9j0k1l2m3n4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "responders",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("specialisation", sa.String(length=40), nullable=False),
        sa.Column(
            "availability",
            sa.String(length=16),
            nullable=False,
            server_default="AVAILABLE",
        ),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("lon", sa.Float(), nullable=True),
        sa.Column("gps_updated_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_responders_availability", "responders", ["availability"], unique=False
    )

    op.create_table(
        "assignments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("report_id", sa.Integer(), nullable=False),
        sa.Column("responder_id", sa.Integer(), nullable=False),
        sa.Column(
            "active", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("distance_m", sa.Float(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("explanation", sa.String(length=300), nullable=False),
        sa.Column("route_geometry", sa.JSON(), nullable=False),
        sa.Column("assigned_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["responder_id"], ["responders.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assignments_report_id", "assignments", ["report_id"], unique=False
    )
    op.create_index(
        "ix_assignments_responder_id", "assignments", ["responder_id"], unique=False
    )
    op.create_index(
        "ix_assignments_assigned_at", "assignments", ["assigned_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_assignments_assigned_at", table_name="assignments")
    op.drop_index("ix_assignments_responder_id", table_name="assignments")
    op.drop_index("ix_assignments_report_id", table_name="assignments")
    op.drop_table("assignments")
    op.drop_index("ix_responders_availability", table_name="responders")
    op.drop_table("responders")
