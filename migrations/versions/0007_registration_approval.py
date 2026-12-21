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


def _ensure_check_constraint(table: str, name: str, condition: str) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {
        constraint.get("name")
        for constraint in inspector.get_check_constraints(table)
    }
    # 0005 supplied a full name, so Alembic's naming convention added
    # a second prefix. Legacy databases may have the single prefix.
    if existing.isdisjoint({name, f"ck_{table}_{name}"}):
        with op.batch_alter_table(
            table, reflect_kwargs={"resolve_fks": False}
        ) as batch_op:
            batch_op.create_check_constraint(name, condition)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "registration_status" not in user_columns:
        op.add_column(
            "users",
            sa.Column(
                "registration_status",
                sa.String(length=20),
                server_default="APPROVED",
                nullable=False,
            ),
        )

    inspector = sa.inspect(op.get_bind())
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "rejection_reason" not in user_columns:
        op.add_column("users", sa.Column("rejection_reason", sa.Text(), nullable=True))

    op.execute(
        sa.text(
            "UPDATE users "
            "SET registration_status = 'PENDING' "
            "WHERE role = 'STUDENT' "
            "AND is_active = false "
            "AND registration_status = 'APPROVED'"
        )
    )

    # SQLite cannot reflect expression indexes. Let the database check the
    # name, including when a previous downgrade retained this index.
    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        if_not_exists=True,
    )

    # Some deployed branches used revision ID 0005 for registration approval.
    # Their databases therefore skipped main's 0005 domain constraints.
    _ensure_check_constraint(
        "tracks",
        "ck_tracks_duration_seconds_non_negative",
        "duration_seconds IS NULL OR duration_seconds >= 0",
    )
    _ensure_check_constraint(
        "tracks",
        "ck_tracks_media_size_bytes_non_negative",
        "media_size_bytes IS NULL OR media_size_bytes >= 0",
    )
    _ensure_check_constraint(
        "playlist_items",
        "ck_playlist_items_position_positive",
        "position >= 1",
    )
    _ensure_check_constraint(
        "schedules",
        "ck_schedules_volume_range",
        "volume >= 0 AND volume <= 100",
    )
    _ensure_check_constraint(
        "schedules",
        "ck_schedules_time_range",
        "start_time < end_time",
    )
    _ensure_check_constraint(
        "playback_events",
        "ck_playback_events_time_order",
        "ended_at IS NULL OR ended_at >= started_at",
    )


def downgrade() -> None:
    # Retain registration decisions and constraints for deployments that arrived
    # here from the legacy revision-0005 branch. Older application versions
    # ignore these additive columns and indexes.
    pass
