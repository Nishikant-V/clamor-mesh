"""add local emergency facilities and simulated dispatches

Revision ID: m2n3o4p5q6r7
Revises: l1m2n3o4p5q6
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "m2n3o4p5q6r7"
down_revision: Union[str, Sequence[str], None] = "l1m2n3o4p5q6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    # create_all() in the app lifespan may already have created these tables on
    # an unstamped DB; keep the migration idempotent.
    if not _has_table("emergency_facilities"):
        op.create_table(
            "emergency_facilities",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("source_ref", sa.String(length=64), nullable=False),
            sa.Column("name", sa.String(length=160), nullable=False),
            sa.Column("category", sa.String(length=24), nullable=False),
            sa.Column("lat", sa.Float(), nullable=False),
            sa.Column("lon", sa.Float(), nullable=False),
            sa.Column("address", sa.String(length=400), nullable=False, server_default=""),
            sa.Column("phone", sa.String(length=80), nullable=False, server_default=""),
            sa.Column("website", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("email", sa.String(length=160), nullable=False, server_default=""),
            sa.Column(
                "source",
                sa.String(length=80),
                nullable=False,
                server_default="OpenStreetMap",
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_emergency_facilities_source_ref",
            "emergency_facilities",
            ["source_ref"],
            unique=True,
        )
        op.create_index(
            "ix_emergency_facilities_name",
            "emergency_facilities",
            ["name"],
            unique=False,
        )
        op.create_index(
            "ix_emergency_facilities_category",
            "emergency_facilities",
            ["category"],
            unique=False,
        )

    if not _has_table("dispatches"):
        op.create_table(
            "dispatches",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("report_id", sa.Integer(), nullable=False),
            sa.Column("facility_id", sa.Integer(), nullable=False),
            sa.Column("responder_category", sa.String(length=24), nullable=False),
            sa.Column(
                "status",
                sa.String(length=32),
                nullable=False,
                server_default="dispatch_initiated",
            ),
            sa.Column("distance_m", sa.Float(), nullable=False),
            sa.Column("duration_s", sa.Float(), nullable=False),
            sa.Column("route_geometry", sa.JSON(), nullable=False),
            sa.Column(
                "simulated",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(
                ["facility_id"], ["emergency_facilities.id"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_dispatches_report_id", "dispatches", ["report_id"], unique=False
        )
        op.create_index(
            "ix_dispatches_facility_id", "dispatches", ["facility_id"], unique=False
        )
        op.create_index(
            "ix_dispatches_status", "dispatches", ["status"], unique=False
        )
        op.create_index(
            "ix_dispatches_created_at", "dispatches", ["created_at"], unique=False
        )


def downgrade() -> None:
    if _has_table("dispatches"):
        for index in (
            "ix_dispatches_created_at",
            "ix_dispatches_status",
            "ix_dispatches_facility_id",
            "ix_dispatches_report_id",
        ):
            try:
                op.drop_index(index, table_name="dispatches")
            except Exception:
                pass
        op.drop_table("dispatches")
    if _has_table("emergency_facilities"):
        for index in (
            "ix_emergency_facilities_category",
            "ix_emergency_facilities_name",
            "ix_emergency_facilities_source_ref",
        ):
            try:
                op.drop_index(index, table_name="emergency_facilities")
            except Exception:
                pass
        op.drop_table("emergency_facilities")
