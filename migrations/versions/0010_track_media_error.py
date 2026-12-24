"""Remember why a song's audio could not be downloaded.

Revision ID: 0010_track_media_error
Revises: 0009_track_dislikes
"""

from alembic import op
import sqlalchemy as sa


revision = "0010_track_media_error"
down_revision = "0009_track_dislikes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tracks", sa.Column("media_error", sa.String(length=500), nullable=True))


def downgrade() -> None:
    op.drop_column("tracks", "media_error")
