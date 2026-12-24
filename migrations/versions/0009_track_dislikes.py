"""Add dislikes, which take a song out once enough of them gather.

Revision ID: 0009_track_dislikes
Revises: 0008_track_likes
"""

from alembic import op
import sqlalchemy as sa


revision = "0009_track_dislikes"
down_revision = "0008_track_likes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "track_dislikes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_track_dislikes_user_id_users"
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name="fk_track_dislikes_track_id_tracks"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_track_dislikes"),
        sa.UniqueConstraint("user_id", "track_id", name="uq_track_dislikes_user_track"),
    )
    op.create_index("ix_track_dislikes_user_id", "track_dislikes", ["user_id"])
    op.create_index("ix_track_dislikes_track_id", "track_dislikes", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_track_dislikes_track_id", table_name="track_dislikes")
    op.drop_index("ix_track_dislikes_user_id", table_name="track_dislikes")
    op.drop_table("track_dislikes")
