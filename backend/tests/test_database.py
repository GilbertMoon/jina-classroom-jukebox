from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import Base, Track, User
from backend.app.models.entities import MediaStatus, UserRole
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
