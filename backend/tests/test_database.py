from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import Base, SongRequest, Track, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.seed import seed_demo_data


EXPECTED_TABLES = {
    "alembic_version",
    "control_audit_logs",
    "playback_events",
    "playlist_items",
    "playlists",
    "schedules",
    "requests",
    "system_settings",
    "track_dislikes",
    "track_likes",
    "tracks",
    "users",
    "wish_list_items",
}


def test_models_can_be_saved_and_loaded() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            User(name="Jina", email="jina@example.com", role=UserRole.ADMIN)
        )
        session.add(
            Track(title="Test Track", media_status=MediaStatus.NOT_AVAILABLE)
        )
        session.commit()

    with Session(engine) as session:
        assert session.scalar(select(User).where(User.email == "jina@example.com"))
        assert session.scalar(select(Track).where(Track.title == "Test Track"))


def test_demo_seed_is_repeatable() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        seed_demo_data(session)
        seed_demo_data(session)

        assert session.scalar(select(func.count()).select_from(User)) == 2
        assert session.scalar(select(func.count()).select_from(Track)) == 1


def test_database_rejects_negative_track_duration() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            Track(
                title="Invalid Track",
                duration_seconds=-1,
                media_status=MediaStatus.NOT_AVAILABLE,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def test_data_survives_database_engine_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "restart-test.db"
    database_url = f"sqlite+pysqlite:///{database_path.as_posix()}"
    first_engine = create_engine(database_url)
    Base.metadata.create_all(first_engine)

    with Session(first_engine) as session:
        session.add(
            Track(
                title="Persistent Track",
                media_status=MediaStatus.NOT_AVAILABLE,
            )
        )
        session.commit()
    first_engine.dispose()

    restarted_engine = create_engine(database_url)
    with Session(restarted_engine) as session:
        assert session.scalar(
            select(Track).where(Track.title == "Persistent Track")
        )
    restarted_engine.dispose()


def test_initial_migration_upgrades_and_downgrades(
    tmp_path: Path, monkeypatch
) -> None:
    database_path = tmp_path / "migration-test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{database_path.as_posix()}")
    config = Config("alembic.ini")

    command.upgrade(config, "head")
    engine = create_engine(f"sqlite+pysqlite:///{database_path.as_posix()}")
    assert set(inspect(engine).get_table_names()) == EXPECTED_TABLES

    command.downgrade(config, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]


def test_songs_deleted_before_the_update_become_removed_songs(
    tmp_path: Path, monkeypatch
) -> None:
    url = f"sqlite+pysqlite:///{(tmp_path / 'removed.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    engine = create_engine(url)
    reasons = ["관리자가 재생 목록에서 삭제했어요.", "수업에 맞지 않음"]
    with Session(engine) as session:
        admin = User(name="Admin", email="admin@example.com", role=UserRole.ADMIN)
        for reason in reasons:
            session.add(SongRequest(
                requester=admin,
                reviewer=admin,
                track=Track(title=reason, media_status=MediaStatus.BLOCKED),
                status=RequestStatus.REJECTED,
                reject_reason=reason,
            ))
        session.commit()

    # 0012 이전으로 돌아갔다가 다시 올려서, 옛 문구가 남아 있던 DB 를 만듦
    command.downgrade(config, "0011_student_password_reset")
    command.upgrade(config, "head")
    with Session(engine) as session:
        deleted, rejected = (
            session.scalar(select(SongRequest).join(Track, SongRequest.track).where(Track.title == title))
            for title in reasons
        )
        assert deleted.reviewed_by is None
        assert "새로 신청해 주세요" in deleted.reject_reason
        # 관리자가 직접 적은 반려 사유는 그대로 둠
        assert rejected.reviewed_by is not None
        assert rejected.reject_reason == reasons[1]
    engine.dispose()


@pytest.mark.filterwarnings("error::sqlalchemy.exc.SAWarning")
def test_sqlite_registration_index_survives_migration_round_trip(
    tmp_path: Path, monkeypatch
) -> None:
    url = f"sqlite+pysqlite:///{(tmp_path / 'registration.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    engine = create_engine(url)
    with Session(engine) as session:
        session.add(User(name="Jina", email="Jina@example.com"))
        session.commit()

    # 0007 keeps registration data and the lower(email) index on downgrade.
    # Roll back through the batch migrations that reference users, then reapply.
    command.downgrade(config, "0002")
    command.upgrade(config, "head")

    inspector = inspect(engine)
    for table, expected in {
        "requests": {"user_id", "reviewed_by", "track_id"},
        "playlist_items": {"playlist_id", "track_id"},
        "schedules": {"playlist_id"},
        "playback_events": {"schedule_id", "track_id"},
    }.items():
        assert {
            column
            for key in inspector.get_foreign_keys(table)
            for column in key["constrained_columns"]
        } == expected

    with Session(engine) as session:
        assert session.scalar(select(User.email)) == "Jina@example.com"
        session.add(User(name="Duplicate", email="jina@example.com"))
        with pytest.raises(IntegrityError, match="uq_users_email_lower"):
            session.commit()
    engine.dispose()
