import asyncio
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier, Event, Lock
import time
from uuid import UUID
from zoneinfo import ZoneInfo

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from backend.app.api import media as media_api
from backend.app.api import song_requests as song_requests_api
from backend.app.api.player import player
from backend.app.config import is_ytdlp_enabled
from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import (
    Base,
    Playlist,
    PlaylistItem,
    Schedule,
    SongRequest,
    Track,
    User,
)
from backend.app.models.entities import MediaStatus, UserRole
from backend.app.security import hash_password
from backend.app.services.emergency import is_emergency_stopped
from backend.app.services.login_security import login_attempt_limiter
from backend.app.services.media import MediaInspection, recover_stale_processing_tracks
from backend.app.services.mpd_player import MpdPlayer, MpdSettings
from backend.app.services.player import FakePlayer, Track as PlayerTrack
from backend.app.services.scheduler import schedule_runner


@pytest.fixture(autouse=True)
def file_backed_database(tmp_path: Path, monkeypatch) -> Generator[None, None, None]:
    """Use a WAL file-backed SQLite DB so concurrent sessions have independent connections."""
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MAX_MEDIA_SIZE_MB", "50")
    monkeypatch.setenv("YTDLP_ENABLED", "true")
    monkeypatch.setenv("LOUDNORM_ENABLED", "true")
    monkeypatch.setenv("LOUDNORM_ON_UPLOAD", "false")

    db_path = tmp_path / "concurrency.db"
    engine = create_engine(
        f"sqlite+pysqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_wal(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    testing_session = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)

    with testing_session() as session:
        session.add_all(
            [
                User(
                    name="Admin",
                    email="admin@example.com",
                    role=UserRole.ADMIN,
                    password_hash=hash_password("admin-password"),
                ),
                User(
                    name="Student One",
                    email="student1@example.com",
                    role=UserRole.STUDENT,
                    password_hash=hash_password("student-password"),
                ),
                User(
                    name="Student Two",
                    email="student2@example.com",
                    role=UserRole.STUDENT,
                    password_hash=hash_password("student-password"),
                ),
            ]
        )
        session.commit()

    def override_get_db():
        with testing_session() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.state.testing_session = testing_session
    player.use_fake()
    player.reset()
    schedule_runner.reset()
    login_attempt_limiter.reset()
    yield
    player.use_fake()
    player.reset()
    schedule_runner.reset()
    login_attempt_limiter.reset()
    app.dependency_overrides.clear()
    del app.state.testing_session
    Base.metadata.drop_all(engine)
    engine.dispose()


async def _login(client: AsyncClient, email: str, password: str) -> str:
    response = await client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


async def _create_and_approve_track(
    video_id: str = "dQw4w9WgXcQ", title: str = "Concurrent Song"
) -> str:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as student:
        student_csrf = await _login(student, "student1@example.com", "student-password")
        created = await student.post(
            "/api/requests",
            headers={"X-CSRF-Token": student_csrf},
            json={
                "youtube_url": f"https://youtu.be/{video_id}",
                "title": title,
                "artist_or_channel": "Test Artist",
            },
        )
        assert created.status_code == 201
        request_id = created.json()["id"]

    async with AsyncClient(transport=transport, base_url="http://test") as admin:
        admin_csrf = await _login(admin, "admin@example.com", "admin-password")
        approved = await admin.post(
            f"/api/requests/{request_id}/review",
            headers={"X-CSRF-Token": admin_csrf},
            json={"decision": "APPROVE"},
        )
        assert approved.status_code == 200
        return approved.json()["track_id"]


def test_concurrent_ytdlp_for_same_approved_track_runs_only_once_and_preserves_processing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=180),
    )

    download_started = Event()
    allow_finish = Event()
    download_calls = 0

    def slow_download_source(youtube_url, destination_dir, **kwargs):
        nonlocal download_calls
        download_calls += 1
        download_started.set()
        assert allow_finish.wait(timeout=5)
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(b"ytdlp-raw-concurrent")
        return source_file

    def fake_normalize(input_path, output_path, extension, **kwargs):
        Path(output_path).write_bytes(b"ytdlp-concurrent-mp3")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", slow_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    async def scenario():
        track_id = await _create_and_approve_track()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin_a:
            csrf_a = await _login(admin_a, "admin@example.com", "admin-password")
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as admin_b:
                csrf_b = await _login(admin_b, "admin@example.com", "admin-password")

                first_task = asyncio.create_task(
                    admin_a.post(
                        "/api/media/ytdlp",
                        headers={"X-CSRF-Token": csrf_a},
                        json={"track_id": track_id, "apply_loudnorm": True},
                    )
                )
                try:
                    assert await asyncio.to_thread(download_started.wait, 5)

                    second_response = await admin_b.post(
                        "/api/media/ytdlp",
                        headers={"X-CSRF-Token": csrf_b},
                        json={"track_id": track_id, "apply_loudnorm": True},
                    )
                    with app.state.testing_session() as session:
                        mid_track = session.get(Track, UUID(track_id))
                        assert mid_track is not None
                        assert mid_track.media_status == MediaStatus.PROCESSING
                finally:
                    allow_finish.set()
                first_response = await first_task
                return track_id, first_response, second_response

    track_id, first_response, second_response = asyncio.run(scenario())
    assert first_response.status_code == 200
    assert second_response.status_code == 409
    assert download_calls == 1
    with app.state.testing_session() as session:
        track = session.get(Track, UUID(track_id))
        assert track is not None and track.media_status == MediaStatus.READY


def test_approved_songs_download_two_at_a_time_and_never_twice(monkeypatch) -> None:
    monkeypatch.setattr(song_requests_api, "is_ytdlp_enabled", is_ytdlp_enabled)
    monkeypatch.setattr(media_api, "approval_downloads", asyncio.Semaphore(2))
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=180),
    )
    two_running = Barrier(3)
    allow_finish = Event()
    counter = Lock()
    downloads: list[str] = []
    running = most_running = 0

    def slow_download_source(youtube_url, destination_dir, **kwargs):
        nonlocal running, most_running
        with counter:
            downloads.append(youtube_url)
            running += 1
            most_running = max(most_running, running)
            waits = len(downloads) <= 2
        if waits:
            two_running.wait(timeout=10)
            assert allow_finish.wait(timeout=10)
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(youtube_url.encode())
        with counter:
            running -= 1
        return source_file

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", slow_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer,
        "normalize",
        lambda source, output, extension, **kwargs: Path(output).write_bytes(
            Path(source).read_bytes() + b"-mp3"
        ),
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await _login(student, "student1@example.com", "student-password")
            ids = []
            for video_id in ("dQw4w9WgXcQ", "9bZkp7q19f0", "kJQP7kiw5Fk"):
                created = await student.post(
                    "/api/requests",
                    headers={"X-CSRF-Token": csrf},
                    json={"youtube_url": f"https://youtu.be/{video_id}", "title": video_id},
                )
                ids.append(created.json()["id"])
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await _login(admin, "admin@example.com", "admin-password")

            def approve(request_id):
                return admin.post(
                    f"/api/requests/{request_id}/review",
                    headers={"X-CSRF-Token": csrf},
                    json={"decision": "APPROVE"},
                )

            # 시험용 클라이언트는 뒤에서 하는 일까지 끝나야 응답을 돌려줌
            tasks = [asyncio.create_task(approve(request_id)) for request_id in ids]
            try:
                await asyncio.to_thread(two_running.wait, 10)
                for _ in range(100):
                    listed = (await admin.get("/api/requests")).json()
                    if all(item["media_status"] == "PROCESSING" for item in listed):
                        break
                    await asyncio.sleep(0.05)
                again = await approve(ids[0])
                manual = await admin.post(
                    "/api/media/ytdlp",
                    headers={"X-CSRF-Token": csrf},
                    json={"track_id": listed[0]["track_id"]},
                )
            finally:
                allow_finish.set()
            approved = await asyncio.gather(*tasks)
            return listed, again, manual, approved, (await admin.get("/api/requests")).json()

    listed, again, manual, approved, finished = asyncio.run(scenario())
    assert [(item["status"], item["media_status"]) for item in listed] == [
        ("APPROVED", "PROCESSING")
    ] * 3
    assert (again.status_code, manual.status_code) == (409, 409)
    assert [response.status_code for response in approved] == [200] * 3
    assert [item["media_status"] for item in finished] == ["READY"] * 3
    assert (len(downloads), most_running) == (3, 2)


def test_manual_upload_is_blocked_while_ytdlp_is_processing(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=120),
    )

    download_started = Event()
    allow_finish = Event()

    def slow_download_source(youtube_url, destination_dir, **kwargs):
        download_started.set()
        assert allow_finish.wait(timeout=5)
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(b"ytdlp-raw-winner")
        return source_file

    def fake_normalize(input_path, output_path, extension, **kwargs):
        Path(output_path).write_bytes(b"ytdlp-winner-bytes")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", slow_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    async def scenario():
        track_id = await _create_and_approve_track()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin_a:
            csrf_a = await _login(admin_a, "admin@example.com", "admin-password")
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as admin_b:
                csrf_b = await _login(admin_b, "admin@example.com", "admin-password")

                ytdlp_task = asyncio.create_task(
                    admin_a.post(
                        "/api/media/ytdlp",
                        headers={"X-CSRF-Token": csrf_a},
                        json={"track_id": track_id, "apply_loudnorm": True},
                    )
                )
                try:
                    assert await asyncio.to_thread(download_started.wait, 5)

                    upload_response = await admin_b.post(
                        "/api/media/upload",
                        headers={"X-CSRF-Token": csrf_b},
                        data={"track_id": track_id, "rights_confirmed": "true"},
                        files={"file": ("manual.mp3", b"manual-loser", "audio/mpeg")},
                    )
                finally:
                    allow_finish.set()
                ytdlp_response = await ytdlp_task
                return track_id, ytdlp_response, upload_response

    track_id, ytdlp_response, upload_response = asyncio.run(scenario())
    assert upload_response.status_code == 409
    assert ytdlp_response.status_code == 200
    with app.state.testing_session() as session:
        track = session.get(Track, UUID(track_id))
        assert track is not None
        assert track.media_status == MediaStatus.READY
        assert (
            media_api.get_media_root() / track.media_path
        ).read_bytes() == b"ytdlp-winner-bytes"


def test_concurrent_direct_ytdlp_for_same_new_video_returns_409_not_500(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=150),
    )

    download_started = Event()
    allow_finish = Event()
    download_calls = 0

    def slow_download_source(youtube_url, destination_dir, **kwargs):
        nonlocal download_calls
        download_calls += 1
        download_started.set()
        assert allow_finish.wait(timeout=5)
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(b"direct-ytdlp-raw-winner")
        return source_file

    def fake_normalize(input_path, output_path, extension, **kwargs):
        Path(output_path).write_bytes(b"direct-ytdlp-winner")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", slow_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    def submit_direct_ytdlp(barrier: Barrier) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                csrf = await _login(admin, "admin@example.com", "admin-password")
                await asyncio.to_thread(barrier.wait, 5)
                resp = await admin.post(
                    "/api/media/direct-ytdlp",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                        "title": "Direct Concurrent Song",
                        "apply_loudnorm": True,
                    },
                )
                return resp.status_code

        return asyncio.run(_call())

    barrier = Barrier(2)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit_direct_ytdlp, barrier)
            f2 = pool.submit(submit_direct_ytdlp, barrier)
            assert download_started.wait(timeout=5)
            time.sleep(0.05)
            allow_finish.set()
            statuses = sorted([f1.result(timeout=10), f2.result(timeout=10)])
    finally:
        allow_finish.set()

    assert statuses == [200, 409]
    assert download_calls == 1
    with app.state.testing_session() as session:
        tracks = session.scalars(select(Track)).all()
        assert len(tracks) == 1
        assert tracks[0].media_status == MediaStatus.READY


def test_concurrent_cross_column_hash_collision_is_blocked(monkeypatch) -> None:
    def fake_inspect(path, extension):
        file_path = Path(path)
        if file_path.read_bytes() == b"final-Y":
            file_path.write_bytes(b"final-Y+rg")
        return MediaInspection(duration_seconds=100)

    def fake_normalize(input_path, output_path, extension, **kwargs):
        Path(output_path).write_bytes(b"final-Y")

    monkeypatch.setattr(media_api.manual_upload_provider, "inspect", fake_inspect)
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    def upload_track(
        title: str, raw_bytes: bytes, apply_loudnorm: str, barrier: Barrier
    ) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                csrf = await _login(admin, "admin@example.com", "admin-password")
                await asyncio.to_thread(barrier.wait, 5)
                resp = await admin.post(
                    "/api/media/direct-upload",
                    headers={"X-CSRF-Token": csrf},
                    data={"title": title, "apply_loudnorm": apply_loudnorm},
                    files={"file": (f"{title}.mp3", raw_bytes, "audio/mpeg")},
                )
                return resp.status_code

        return asyncio.run(_call())

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        # Track A: source=raw-X -> final=final-Y+rg; Track B: source=final-Y -> final=final-Y+rg
        f1 = pool.submit(upload_track, "TrackA", b"raw-X", "true", barrier)
        f2 = pool.submit(upload_track, "TrackB", b"final-Y", "false", barrier)
        statuses = sorted([f1.result(timeout=10), f2.result(timeout=10)])

    assert statuses == [200, 409]
    with app.state.testing_session() as session:
        tracks = session.scalars(select(Track)).all()
        assert len(tracks) == 1
        assert [p.name for p in media_api.get_media_root().iterdir()] == [
            tracks[0].media_path
        ]


def test_recover_stale_processing_tracks_resets_only_orphaned_processing_tracks() -> None:
    with app.state.testing_session() as session:
        stuck = Track(title="Stuck", media_status=MediaStatus.PROCESSING, media_path=None)
        ready = Track(
            title="Ready", media_status=MediaStatus.READY, media_path="ready.mp3"
        )
        waiting = Track(
            title="Waiting",
            media_status=MediaStatus.PENDING_ACQUISITION,
            media_path=None,
        )
        session.add_all([stuck, ready, waiting])
        session.commit()
        stuck_id, ready_id, waiting_id = stuck.id, ready.id, waiting.id

    with app.state.testing_session() as session:
        recovered = recover_stale_processing_tracks(session)
        assert recovered == 1

    with app.state.testing_session() as session:
        stuck = session.get(Track, stuck_id)
        assert stuck.media_status == MediaStatus.PENDING_ACQUISITION
        assert "서버가 다시 시작" in stuck.media_error
        assert session.get(Track, ready_id).media_status == MediaStatus.READY
        waiting = session.get(Track, waiting_id)
        assert waiting.media_status == MediaStatus.PENDING_ACQUISITION
        assert waiting.media_error is None


def test_concurrent_student_requests_for_same_new_video_and_double_submit() -> None:
    def submit_request(email: str, barrier: Barrier) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                csrf = await _login(client, email, "student-password")
                await asyncio.to_thread(barrier.wait, 5)
                resp = await client.post(
                    "/api/requests",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                        "title": "Shared Hit",
                    },
                )
                return resp.status_code

        return asyncio.run(_call())

    # Two different students concurrently request the same brand-new video.
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit_request, "student1@example.com", barrier)
        f2 = pool.submit(submit_request, "student2@example.com", barrier)
        statuses = sorted([f1.result(timeout=10), f2.result(timeout=10)])

    assert statuses == [201, 201]
    with app.state.testing_session() as session:
        assert len(session.scalars(select(Track)).all()) == 1
        assert len(session.scalars(select(SongRequest)).all()) == 2

    # Same student double-submits a different video concurrently -> {201, 409}, never 500.
    def submit_same_student(barrier_same: Barrier) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                csrf = await _login(client, "student1@example.com", "student-password")
                await asyncio.to_thread(barrier_same.wait, 5)
                resp = await client.post(
                    "/api/requests",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "youtube_url": "https://youtu.be/9bZkp7q19f0",
                        "title": "Double Click Song",
                    },
                )
                return resp.status_code

        return asyncio.run(_call())

    barrier_same = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        s1 = pool.submit(submit_same_student, barrier_same)
        s2 = pool.submit(submit_same_student, barrier_same)
        same_statuses = sorted([s1.result(timeout=10), s2.result(timeout=10)])

    assert same_statuses == [201, 409]


def test_concurrent_playlist_activation_keeps_single_active_playlist() -> None:
    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        track = Track(
            title="Ready Song",
            duration_seconds=120,
            media_status=MediaStatus.READY,
            media_path="ready.mp3",
        )
        pl_a = Playlist(name="Mix A", is_active=False, created_by=admin.id)
        pl_b = Playlist(name="Mix B", is_active=False, created_by=admin.id)
        pl_a.items = [PlaylistItem(track=track, position=1)]
        pl_b.items = [PlaylistItem(track=track, position=1)]
        session.add_all([track, pl_a, pl_b])
        session.commit()
        pl_a_id, pl_b_id = str(pl_a.id), str(pl_b.id)

    def activate(playlist_id: str, barrier: Barrier) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                csrf = await _login(admin, "admin@example.com", "admin-password")
                await asyncio.to_thread(barrier.wait, 5)
                resp = await admin.post(
                    f"/api/playlists/{playlist_id}/activate",
                    headers={"X-CSRF-Token": csrf},
                )
                return resp.status_code

        return asyncio.run(_call())

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(activate, pl_a_id, barrier)
        r2 = pool.submit(activate, pl_b_id, barrier)
        assert sorted([r1.result(timeout=10), r2.result(timeout=10)]) == [200, 200]

    with app.state.testing_session() as session:
        active_playlists = session.scalars(
            select(Playlist).where(Playlist.is_active.is_(True))
        ).all()
        assert len(active_playlists) == 1


def test_concurrent_overlapping_schedules_allow_only_one() -> None:
    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        track = Track(
            title="Morning Song",
            duration_seconds=180,
            media_status=MediaStatus.READY,
            media_path="morning.mp3",
        )
        playlist = Playlist(name="Active Mix", is_active=True, created_by=admin.id)
        playlist.items = [PlaylistItem(track=track, position=1)]
        session.add_all([track, playlist])
        session.commit()
        playlist_id = str(playlist.id)

    def create_schedule(name: str, start: str, end: str, barrier: Barrier) -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                csrf = await _login(admin, "admin@example.com", "admin-password")
                await asyncio.to_thread(barrier.wait, 5)
                resp = await admin.post(
                    "/api/schedules",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "name": name,
                        "weekdays": [0],
                        "start_time": start,
                        "end_time": end,
                        "timezone": "Asia/Seoul",
                        "playlist_id": playlist_id,
                        "volume": 30,
                        "is_enabled": True,
                    },
                )
                return resp.status_code

        return asyncio.run(_call())

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(create_schedule, "Slot A", "08:00", "09:00", barrier)
        f2 = pool.submit(create_schedule, "Slot B", "08:30", "09:30", barrier)
        statuses = sorted([f1.result(timeout=10), f2.result(timeout=10)])

    assert statuses == [201, 409]
    with app.state.testing_session() as session:
        schedules = session.scalars(select(Schedule)).all()
        assert len(schedules) == 1


def test_emergency_stop_persists_immediately_while_slow_mpd_holds_playback_lock() -> None:
    load_entered = Event()
    allow_load_finish = Event()

    class SlowLoadPlayer(FakePlayer):
        def load_playlist(self, tracks) -> None:
            load_entered.set()
            assert allow_load_finish.wait(timeout=5)
            super().load_playlist(tracks)

    player.use_backend(SlowLoadPlayer(), "slow-mpd")

    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        track = Track(
            title="Scheduled Song",
            duration_seconds=180,
            media_status=MediaStatus.READY,
            media_path="scheduled.mp3",
        )
        playlist = Playlist(name="Scheduled Mix", is_active=True, created_by=admin.id)
        playlist.items = [PlaylistItem(track=track, position=1)]
        session.add_all([track, playlist])
        session.flush()
        schedule = Schedule(
            name="Morning Slot",
            weekdays=[0],
            start_time=datetime.strptime("08:00", "%H:%M").time(),
            end_time=datetime.strptime("09:00", "%H:%M").time(),
            timezone="Asia/Seoul",
            playlist_id=playlist.id,
            volume=25,
            is_enabled=True,
        )
        session.add(schedule)
        session.commit()

    def run_scheduler_tick() -> None:
        now = datetime(2026, 10, 26, 8, 15, tzinfo=ZoneInfo("Asia/Seoul"))
        with app.state.testing_session() as session:
            schedule_runner.evaluate(now, session)

    def trigger_emergency_stop() -> int:
        async def _call() -> int:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                csrf = await _login(admin, "admin@example.com", "admin-password")
                resp = await admin.put(
                    "/api/player/emergency",
                    headers={"X-CSRF-Token": csrf},
                    json={"enabled": True},
                )
                return resp.status_code

        return asyncio.run(_call())

    with ThreadPoolExecutor(max_workers=2) as pool:
        sched_future = pool.submit(run_scheduler_tick)
        try:
            assert load_entered.wait(timeout=5)

            emergency_future = pool.submit(trigger_emergency_stop)

            # Verify emergency_stopped is persisted in DB BEFORE slow load_playlist releases playback_lock.
            deadline = time.monotonic() + 1.0
            persisted = False
            while time.monotonic() < deadline:
                with app.state.testing_session() as check_session:
                    if is_emergency_stopped(check_session):
                        persisted = True
                        break
                time.sleep(0.02)
            assert persisted is True
        finally:
            allow_load_finish.set()

        sched_future.result(timeout=10)
        assert emergency_future.result(timeout=10) == 200

    assert player.status()["playback_state"] == "stopped"


def test_mpd_player_status_is_thread_safe_during_concurrent_updates(
    tmp_path: Path,
) -> None:
    music_root = tmp_path / "music"
    music_root.mkdir()
    track_file = music_root / "track-1.mp3"
    track_file.write_bytes(b"mp3")

    state_lock = Lock()
    shared_state = {"playlist": [], "state": "stop", "song": 0, "volume": 30}

    class ThreadSafeFakeMpdClient:
        def __init__(self) -> None:
            self.timeout = None
            self.idletimeout = None

        def connect(self, host, port):
            pass

        def close(self):
            pass

        def disconnect(self):
            pass

        def update(self):
            pass

        def replay_gain_mode(self, mode):
            pass

        def clear(self):
            with state_lock:
                shared_state["playlist"] = []

        def add(self, uri):
            with state_lock:
                shared_state["playlist"].append(uri)

        def setvol(self, volume):
            with state_lock:
                shared_state["volume"] = int(volume)

        def status(self):
            with state_lock:
                return {
                    "state": shared_state["state"],
                    "song": str(shared_state["song"]),
                    "elapsed": "5.0",
                    "duration": "120.0",
                    "volume": str(shared_state["volume"]),
                }

        def playlistinfo(self):
            with state_lock:
                return [
                    {"file": uri, "duration": "120.0", "pos": str(i), "id": str(i + 1)}
                    for i, uri in enumerate(shared_state["playlist"])
                ]

        def currentsong(self):
            playlist = self.playlistinfo()
            return playlist[0] if playlist else {}

    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, music_root),
        client_factory=ThreadSafeFakeMpdClient,
    )

    def writer() -> None:
        for i in range(25):
            mpd_player.load_playlist(
                [PlayerTrack("1", f"Song {i}", "Artist", 120, track_file.name)]
            )
            mpd_player.set_volume(20 + (i % 30))
            mpd_player.set_muted(i % 2 == 0)

    def reader() -> None:
        for _ in range(50):
            snapshot = mpd_player.status()
            assert snapshot["backend"] == "mpd"
            assert isinstance(snapshot["muted"], bool)

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_write = pool.submit(writer)
        f_read_1 = pool.submit(reader)
        f_read_2 = pool.submit(reader)
        f_write.result(timeout=10)
        f_read_1.result(timeout=10)
        f_read_2.result(timeout=10)
