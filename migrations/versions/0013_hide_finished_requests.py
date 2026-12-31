"""Let students clear finished requests from their own list."""

from alembic import op
import sqlalchemy as sa


revision = "0013_hide_finished_requests"
down_revision = "0012_removed_song_note"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "requests",
        sa.Column("is_hidden", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("requests", "is_hidden")
