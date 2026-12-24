"""Add student likes for requested tracks.

Revision ID: 0008_track_likes
Revises: 0007_reg_approval
"""

from alembic import op
import sqlalchemy as sa


revision = "0008_track_likes"
down_revision = "0007_reg_approval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "track_likes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_track_likes_user_id_users"
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name="fk_track_likes_track_id_tracks"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_track_likes"),
        sa.UniqueConstraint("user_id", "track_id", name="uq_track_likes_user_track"),
    )
    op.create_index("ix_track_likes_user_id", "track_likes", ["user_id"])
    op.create_index("ix_track_likes_track_id", "track_likes", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_track_likes_track_id", table_name="track_likes")
    op.drop_index("ix_track_likes_user_id", table_name="track_likes")
    op.drop_table("track_likes")
