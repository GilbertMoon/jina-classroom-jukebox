"""One-time password resets and per-user session revocation."""

from alembic import op
import sqlalchemy as sa


revision = "0011_student_password_reset"
down_revision = "0010_track_media_error"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("session_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("reset_code_digest", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("reset_expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "reset_expires_at")
    op.drop_column("users", "reset_code_digest")
    op.drop_column("users", "session_version")
