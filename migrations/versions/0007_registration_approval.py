"""Track student registration approval and rejection state.

Revision ID: 0007_reg_approval
Revises: 1647bc8f1f20
"""

from alembic import op
import sqlalchemy as sa


revision = "0007_reg_approval"
down_revision = "1647bc8f1f20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "registration_status",
            sa.String(length=20),
            server_default="APPROVED",
            nullable=False,
        ),
    )
    op.add_column("users", sa.Column("rejection_reason", sa.Text(), nullable=True))
    op.execute(
        sa.text(
            "UPDATE users "
            "SET registration_status = 'PENDING' "
            "WHERE role = 'STUDENT' AND is_active = false"
        )
    )
    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_column("users", "rejection_reason")
    op.drop_column("users", "registration_status")
