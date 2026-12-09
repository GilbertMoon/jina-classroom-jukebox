"""add source_sha256 to tracks

Revision ID: 1647bc8f1f20
Revises: 0006
Create Date: 2026-12-09 13:30:00.949841
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = '1647bc8f1f20'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("tracks") as batch_op:
        batch_op.add_column(
            sa.Column("source_sha256", sa.String(length=64), nullable=True)
        )
        batch_op.create_unique_constraint(
            "uq_tracks_source_sha256", ["source_sha256"]
        )


def downgrade() -> None:
    with op.batch_alter_table("tracks") as batch_op:
        batch_op.drop_constraint("uq_tracks_source_sha256", type_="unique")
        batch_op.drop_column("source_sha256")
