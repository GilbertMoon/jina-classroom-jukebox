"""Show songs an administrator already deleted as removed songs, not as rejections."""

from alembic import op
import sqlalchemy as sa


revision = "0012_removed_song_note"
down_revision = "0011_student_password_reset"
branch_labels = None
depends_on = None

OLD_REASON = "관리자가 재생 목록에서 삭제했어요."
NEW_REASON = "재생 목록을 정리하면서 빠졌어요. 다시 듣고 싶으면 새로 신청해 주세요."


def upgrade() -> None:
    requests = sa.table("requests", sa.column("reject_reason"), sa.column("reviewed_by"))
    op.execute(
        requests.update()
        .where(requests.c.reject_reason == OLD_REASON)
        .values(reject_reason=NEW_REASON, reviewed_by=None)
    )


def downgrade() -> None:
    """The earlier text and reviewer are not kept, and the old version can show this one."""
