import asyncio
from collections.abc import Generator
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.api import health
from backend.app.api import media as media_api
from backend.app.api.player import player
from backend.app.database import get_db
from backend.app.main import app
from backend.app.models import (
    Base,
    ControlAuditLog,
    PlaybackEvent,
    Playlist,
    PlaylistItem,
    Schedule,
    SongRequest,
    Track,
    User,
)
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.security import hash_password
from backend.app.services import media as media_service
from backend.app.services.media import (
    AudioLoudnessNormalizer,
    MediaInspection,
    MediaProcessingError,
)
from backend.app.services.mpd_player import MpdPlayer, MpdSettings
from backend.app.services.player import (
    PlayerConfigurationError,
    Track as PlayerTrack,
)
from backend.app.services.scheduler import schedule_runner


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch) -> Generator[None, None, None]:
    monkeypatch.setenv("MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setenv("MAX_MEDIA_SIZE_MB", "50")
    monkeypatch.setenv("YTDLP_ENABLED", "true")
    monkeypatch.setenv("LOUDNORM_ENABLED", "true")
    monkeypatch.setenv("LOUDNORM_ON_UPLOAD", "false")
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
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
                    name="Student",
                    email="student@example.com",
                    role=UserRole.STUDENT,
                    password_hash=hash_password("student-password"),
                ),
                User(
                    name="Another Student",
                    email="another@example.com",
                    role=UserRole.STUDENT,
                    password_hash=hash_password("another-password"),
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
    yield
    player.use_fake()
    app.dependency_overrides.clear()
    del app.state.testing_session
    Base.metadata.drop_all(engine)
    engine.dispose()


def run(coroutine):
    return asyncio.run(coroutine)


async def get(path: str):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


async def login(client: AsyncClient, email: str, password: str) -> str:
    response = await client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200
    return response.json()["csrf_token"]


async def create_student_request(
    client: AsyncClient,
    csrf_token: str,
    video_id: str = "dQw4w9WgXcQ",
    title: str = "Test Song",
) -> dict:
    response = await client.post(
        "/api/requests",
        headers={"X-CSRF-Token": csrf_token},
        json={
            "youtube_url": f"https://youtu.be/{video_id}",
            "title": title,
            "artist_or_channel": "Test Channel",
        },
    )
    assert response.status_code == 201
    return response.json()


async def approve_request(
    client: AsyncClient, csrf_token: str, request_id: str
) -> dict:
    response = await client.post(
        f"/api/requests/{request_id}/review",
        headers={"X-CSRF-Token": csrf_token},
        json={"decision": "APPROVE"},
    )
    assert response.status_code == 200
    return response.json()


def test_read_root() -> None:
    response = run(get("/"))
    assert response.status_code == 200


def test_health_live() -> None:
    response = run(get("/health/live"))
    assert response.status_code == 200


def test_swagger_docs_are_available() -> None:
    response = run(get("/docs"))
    assert response.status_code == 200
    assert "Swagger UI" in response.text


def test_health_ready_when_database_is_available(monkeypatch) -> None:
    monkeypatch.setattr(health, "engine", create_engine("sqlite+pysqlite:///:memory:"))
    assert run(get("/health/ready")).status_code == 200


def test_health_ready_when_database_is_unavailable(monkeypatch) -> None:
    class UnavailableEngine:
        def connect(self):
            raise OperationalError("SELECT 1", {}, Exception("offline"))

    monkeypatch.setattr(health, "engine", UnavailableEngine())
    assert run(get("/health/ready")).status_code == 503


def test_login_page_is_public() -> None:
    response = run(get("/login"))
    assert response.status_code == 200
    assert "AX2 Classroom Jukebox 로그인" in response.text


def test_invalid_login_uses_generic_error() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/api/auth/login",
                json={"email": "missing@example.com", "password": "wrong-password"},
            )

    response = run(scenario())
    assert response.status_code == 401
    assert response.json()["detail"] == "이메일 또는 비밀번호가 올바르지 않습니다."


def test_admin_can_login_open_dashboard_and_logout() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "admin@example.com", "admin-password")
            me = await client.get("/api/auth/me")
            dashboard = await client.get("/admin")
            logout = await client.post(
                "/api/auth/logout", headers={"X-CSRF-Token": csrf_token}
            )
            after_logout = await client.get("/api/auth/me")
            return me, dashboard, logout, after_logout

    me, dashboard, logout, after_logout = run(scenario())
    assert me.json()["role"] == "ADMIN"
    assert dashboard.status_code == 200
    assert "관리자 운영 대시보드" in dashboard.text
    assert 'id="admin-menu"' in dashboard.text
    assert "Demo Player Online" not in dashboard.text
    assert 'id="playback-control"' in dashboard.text
    assert 'id="player-refresh-button"' in dashboard.text
    assert "마지막 확인:" not in dashboard.text
    assert logout.status_code == 200
    assert after_logout.status_code == 401


def test_anonymous_user_cannot_read_player_status() -> None:
    assert run(get("/api/player/status")).status_code == 401


def test_student_can_read_status_but_cannot_control_player() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "student@example.com", "student-password")
            current_status = await client.get("/api/player/status")
            control = await client.post(
                "/api/player/control",
                json={"action": "play"},
                headers={"X-CSRF-Token": csrf_token},
            )
            return current_status, control

    current_status, control = run(scenario())
    assert current_status.status_code == 200
    assert control.status_code == 403


def test_student_can_open_dashboard_create_and_list_own_request() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "student@example.com", "student-password")
            dashboard = await client.get("/student")
            created = await client.post(
                "/api/requests",
                headers={"X-CSRF-Token": csrf_token},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ?t=4",
                    "title": "Test Song",
                    "artist_or_channel": "Test Channel",
                    "comment": "아침에 듣고 싶어요",
                },
            )
            own_requests = await client.get("/api/requests/me")
            return dashboard, created, own_requests

    dashboard, created, own_requests = run(scenario())
    assert dashboard.status_code == 200
    assert created.status_code == 201
    assert created.json()["youtube_url"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert created.json()["status"] == "PENDING"
    assert [item["title"] for item in own_requests.json()] == ["Test Song"]

    with app.state.testing_session() as session:
        assert len(session.scalars(select(Track)).all()) == 1
        assert len(session.scalars(select(SongRequest)).all()) == 1


@pytest.mark.parametrize(
    "youtube_url",
    [
        "not-a-url",
        "https://example.com/watch?v=dQw4w9WgXcQ",
        "https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=too-short",
    ],
)
def test_invalid_youtube_url_is_rejected(youtube_url: str) -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "student@example.com", "student-password")
            return await client.post(
                "/api/requests",
                headers={"X-CSRF-Token": csrf_token},
                json={"youtube_url": youtube_url, "title": "Test Song"},
            )

    assert run(scenario()).status_code == 422


def test_duplicate_request_is_rejected_and_other_student_has_private_list() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf_token = await login(student, "student@example.com", "student-password")
            payload = {
                "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "title": "Test Song",
            }
            first = await student.post(
                "/api/requests", json=payload, headers={"X-CSRF-Token": csrf_token}
            )
            duplicate = await student.post(
                "/api/requests", json=payload, headers={"X-CSRF-Token": csrf_token}
            )

        async with AsyncClient(transport=transport, base_url="http://test") as other:
            await login(other, "another@example.com", "another-password")
            other_list = await other.get("/api/requests/me")
        return first, duplicate, other_list

    first, duplicate, other_list = run(scenario())
    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert other_list.json() == []


def test_song_request_requires_student_role_and_csrf() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            no_csrf = await student.post(
                "/api/requests",
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Test Song",
                },
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            admin_request = await admin.post(
                "/api/requests",
                headers={"X-CSRF-Token": admin_csrf},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Test Song",
                },
            )
        return no_csrf, admin_request

    no_csrf, admin_request = run(scenario())
    assert no_csrf.status_code == 403
    assert admin_request.status_code == 403


def test_admin_can_list_and_approve_pending_request() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            requests = await admin.get("/api/requests")
            approved = await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "APPROVE"},
            )
            repeated = await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "REJECT", "reject_reason": "too late"},
            )
            return requests, approved, repeated

    requests, approved, repeated = run(scenario())
    assert requests.status_code == 200
    assert requests.json()[0]["requester_email"] == "student@example.com"
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"
    assert approved.json()["reviewed_at"] is not None
    assert repeated.status_code == 409

    with app.state.testing_session() as session:
        song_request = session.scalar(select(SongRequest))
        assert song_request is not None
        assert song_request.status == RequestStatus.APPROVED
        assert song_request.reviewed_by is not None
        assert song_request.track.media_status == MediaStatus.PENDING_ACQUISITION
        audit = session.scalar(
            select(ControlAuditLog).where(ControlAuditLog.action == "request.approve")
        )
        assert audit is not None
        assert audit.payload["request_id"] == str(song_request.id)


def test_rejection_requires_reason_and_is_visible_to_student() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            without_reason = await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "REJECT"},
            )
            rejected = await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "REJECT", "reject_reason": "수업 분위기와 맞지 않아요"},
            )

        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            own_requests = await student.get("/api/requests/me")
        return without_reason, rejected, own_requests

    without_reason, rejected, own_requests = run(scenario())
    assert without_reason.status_code == 422
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert own_requests.json()[0]["reject_reason"] == "수업 분위기와 맞지 않아요"


def test_review_requires_admin_role_and_csrf() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)
            student_review = await student.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": student_csrf},
                json={"decision": "APPROVE"},
            )

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post(
                f"/api/requests/{created['id']}/review",
                json={"decision": "APPROVE"},
            )
        return student_review, no_csrf

    student_review, no_csrf = run(scenario())
    assert student_review.status_code == 403
    assert no_csrf.status_code == 403


def test_admin_can_upload_authorized_audio_for_approved_track(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=123),
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            approved = await approve_request(admin, admin_csrf, created["id"])
            uploaded = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": approved["track_id"],
                    "rights_confirmed": "true",
                    "rights_note": "직접 제작한 수업용 음원",
                },
                files={"file": ("../../lesson.mp3", b"test-audio-bytes", "audio/mpeg")},
            )
            return approved, uploaded

    approved, uploaded = run(scenario())
    assert uploaded.status_code == 200
    assert uploaded.json()["status"] == "READY"
    assert uploaded.json()["duration_seconds"] == 123

    with app.state.testing_session() as session:
        track = session.get(Track, UUID(approved["track_id"]))
        assert track is not None
        assert track.media_status == MediaStatus.READY
        assert track.media_original_filename == "lesson.mp3"
        assert track.rights_status == "CONFIRMED"
        assert track.rights_note == "직접 제작한 수업용 음원"
        assert track.media_path is not None
        media_path = Path(track.media_path)
        assert media_path.name == f"{track.id}.mp3"
        assert media_path.read_bytes() == b"test-audio-bytes"
        audit = session.scalar(
            select(ControlAuditLog).where(ControlAuditLog.action == "media.upload")
        )
        assert audit is not None


def test_media_upload_requires_approval_rights_and_valid_audio(monkeypatch) -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)

        with app.state.testing_session() as session:
            song_request = session.get(SongRequest, UUID(created["id"]))
            track_id = str(song_request.track_id)

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            not_approved = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": track_id,
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.mp3", b"invalid", "audio/mpeg")},
            )
            await approve_request(admin, admin_csrf, created["id"])
            no_rights = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": track_id,
                    "rights_confirmed": "false",
                    "rights_note": "확인 안 됨",
                },
                files={"file": ("song.mp3", b"invalid", "audio/mpeg")},
            )
            bad_extension = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": track_id,
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.exe", b"invalid", "application/octet-stream")},
            )
            monkeypatch.setenv("MAX_MEDIA_SIZE_MB", "0")
            too_large = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": track_id,
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.mp3", b"x", "audio/mpeg")},
            )
            monkeypatch.setenv("MAX_MEDIA_SIZE_MB", "50")
            invalid_audio = await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": track_id,
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.mp3", b"not-really-an-mp3", "audio/mpeg")},
            )
            return not_approved, no_rights, bad_extension, too_large, invalid_audio

    not_approved, no_rights, bad_extension, too_large, invalid_audio = run(scenario())
    assert not_approved.status_code == 409
    assert no_rights.status_code == 422
    assert bad_extension.status_code == 422
    assert too_large.status_code == 413
    assert invalid_audio.status_code == 422


def test_media_upload_requires_admin_and_csrf() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)
            student_upload = await student.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": student_csrf},
                data={
                    "track_id": created["id"],
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.mp3", b"invalid", "audio/mpeg")},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post(
                "/api/media/upload",
                data={
                    "track_id": created["id"],
                    "rights_confirmed": "true",
                    "rights_note": "허가 확인",
                },
                files={"file": ("song.mp3", b"invalid", "audio/mpeg")},
            )
        return student_upload, no_csrf

    student_upload, no_csrf = run(scenario())
    assert student_upload.status_code == 403
    assert no_csrf.status_code == 403


def add_track(title: str, media_status: MediaStatus) -> UUID:
    with app.state.testing_session() as session:
        track = Track(
            title=title,
            artist_or_channel="Test Artist",
            duration_seconds=180,
            media_status=media_status,
            media_path=f"media/{title}.mp3" if media_status == MediaStatus.READY else None,
        )
        session.add(track)
        session.commit()
        return track.id


def add_active_playlist(name: str = "Active Mix") -> UUID:
    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        track = Track(
            title=f"{name} Song",
            artist_or_channel="Test Artist",
            duration_seconds=180,
            media_status=MediaStatus.READY,
            media_path=f"media/{name}.mp3",
        )
        playlist = Playlist(name=name, is_active=True, created_by=admin.id)
        playlist.items = [PlaylistItem(track=track, position=1)]
        session.add(playlist)
        session.commit()
        return playlist.id


def test_logged_in_user_only_sees_ready_tracks() -> None:
    ready_id = add_track("Ready Song", MediaStatus.READY)
    add_track("Waiting Song", MediaStatus.PENDING_ACQUISITION)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            return await student.get("/api/tracks")

    response = run(scenario())
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(ready_id)]


def test_admin_can_create_and_order_playlist() -> None:
    first_id = add_track("First Song", MediaStatus.READY)
    second_id = add_track("Second Song", MediaStatus.READY)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            created = await admin.post(
                "/api/playlists",
                headers={"X-CSRF-Token": csrf},
                json={"name": "Morning Mix", "description": "등교 시간 음악"},
            )
            ordered = await admin.put(
                f"/api/playlists/{created.json()['id']}/items",
                headers={"X-CSRF-Token": csrf},
                json={"track_ids": [str(second_id), str(first_id)]},
            )
            playlists = await admin.get("/api/playlists")
            return created, ordered, playlists

    created, ordered, playlists = run(scenario())
    assert created.status_code == 201
    assert [item["title"] for item in ordered.json()["items"]] == [
        "Second Song",
        "First Song",
    ]
    assert [item["position"] for item in playlists.json()[0]["items"]] == [1, 2]

    with app.state.testing_session() as session:
        actions = set(session.scalars(select(ControlAuditLog.action)).all())
        assert "playlist.create" in actions
        assert "playlist.items.update" in actions


def test_playlist_rejects_duplicate_and_unready_tracks() -> None:
    ready_id = add_track("Ready Song", MediaStatus.READY)
    waiting_id = add_track("Waiting Song", MediaStatus.PENDING_ACQUISITION)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            created = await admin.post(
                "/api/playlists",
                headers={"X-CSRF-Token": csrf},
                json={"name": "Validation Mix"},
            )
            playlist_id = created.json()["id"]
            duplicate = await admin.put(
                f"/api/playlists/{playlist_id}/items",
                headers={"X-CSRF-Token": csrf},
                json={"track_ids": [str(ready_id), str(ready_id)]},
            )
            unready = await admin.put(
                f"/api/playlists/{playlist_id}/items",
                headers={"X-CSRF-Token": csrf},
                json={"track_ids": [str(waiting_id)]},
            )
            return duplicate, unready

    duplicate, unready = run(scenario())
    assert duplicate.status_code == 422
    assert unready.status_code == 409


def test_activating_playlist_deactivates_previous_playlist() -> None:
    track_id = add_track("Ready Song", MediaStatus.READY)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            playlist_ids = []
            for name in ("First Mix", "Second Mix"):
                created = await admin.post(
                    "/api/playlists",
                    headers={"X-CSRF-Token": csrf},
                    json={"name": name},
                )
                playlist_id = created.json()["id"]
                playlist_ids.append(playlist_id)
                await admin.put(
                    f"/api/playlists/{playlist_id}/items",
                    headers={"X-CSRF-Token": csrf},
                    json={"track_ids": [str(track_id)]},
                )
            first_activation = await admin.post(
                f"/api/playlists/{playlist_ids[0]}/activate",
                headers={"X-CSRF-Token": csrf},
            )
            second_activation = await admin.post(
                f"/api/playlists/{playlist_ids[1]}/activate",
                headers={"X-CSRF-Token": csrf},
            )
            playlists = await admin.get("/api/playlists")
            return first_activation, second_activation, playlists, playlist_ids

    first_activation, second_activation, playlists, playlist_ids = run(scenario())
    assert first_activation.status_code == 200
    assert second_activation.status_code == 200
    active_ids = [item["id"] for item in playlists.json() if item["is_active"]]
    assert active_ids == [playlist_ids[1]]


def test_playlist_writes_require_admin_and_csrf() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            student_create = await student.post(
                "/api/playlists",
                headers={"X-CSRF-Token": student_csrf},
                json={"name": "Student Mix"},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post(
                "/api/playlists", json={"name": "No CSRF Mix"}
            )
        return student_create, no_csrf

    student_create, no_csrf = run(scenario())
    assert student_create.status_code == 403
    assert no_csrf.status_code == 403


def test_admin_can_create_update_and_delete_schedule() -> None:
    playlist_id = add_active_playlist()

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            created = await admin.post(
                "/api/schedules",
                headers={"X-CSRF-Token": csrf},
                json={
                    "name": "Morning Class",
                    "weekdays": [0, 1, 2, 3, 4],
                    "start_time": "08:00",
                    "end_time": "09:00",
                    "timezone": "Asia/Seoul",
                    "playlist_id": str(playlist_id),
                    "volume": 25,
                    "is_enabled": True,
                },
            )
            updated = await admin.patch(
                f"/api/schedules/{created.json()['id']}",
                headers={"X-CSRF-Token": csrf},
                json={"volume": 35, "is_enabled": False},
            )
            schedules = await admin.get("/api/schedules")
            deleted = await admin.delete(
                f"/api/schedules/{created.json()['id']}",
                headers={"X-CSRF-Token": csrf},
            )
            return created, updated, schedules, deleted

    created, updated, schedules, deleted = run(scenario())
    assert created.status_code == 201
    assert updated.json()["volume"] == 35
    assert updated.json()["is_enabled"] is False
    assert schedules.json()[0]["playlist_name"] == "Active Mix"
    assert deleted.status_code == 204


def test_schedule_rejects_overlap_cross_midnight_and_inactive_playlist() -> None:
    active_playlist_id = add_active_playlist()
    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        inactive = Playlist(name="Inactive Mix", is_active=False, created_by=admin.id)
        session.add(inactive)
        session.commit()
        inactive_id = inactive.id

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            base = {
                "weekdays": [0],
                "timezone": "Asia/Seoul",
                "playlist_id": str(active_playlist_id),
                "volume": 30,
                "is_enabled": True,
            }
            first = await admin.post(
                "/api/schedules",
                headers={"X-CSRF-Token": csrf},
                json={**base, "name": "First", "start_time": "08:00", "end_time": "09:00"},
            )
            overlap = await admin.post(
                "/api/schedules",
                headers={"X-CSRF-Token": csrf},
                json={**base, "name": "Overlap", "start_time": "08:30", "end_time": "09:30"},
            )
            cross_midnight = await admin.post(
                "/api/schedules",
                headers={"X-CSRF-Token": csrf},
                json={**base, "name": "Night", "start_time": "23:00", "end_time": "01:00"},
            )
            inactive = await admin.post(
                "/api/schedules",
                headers={"X-CSRF-Token": csrf},
                json={
                    **base,
                    "name": "Inactive",
                    "start_time": "09:00",
                    "end_time": "10:00",
                    "playlist_id": str(inactive_id),
                },
            )
            return first, overlap, cross_midnight, inactive

    first, overlap, cross_midnight, inactive = run(scenario())
    assert first.status_code == 201
    assert overlap.status_code == 409
    assert cross_midnight.status_code == 422
    assert inactive.status_code == 409


def test_schedule_runner_starts_and_stops_player_at_slot_boundaries() -> None:
    playlist_id = add_active_playlist("Scheduled Mix")
    with app.state.testing_session() as session:
        schedule = Schedule(
            name="Monday Morning",
            weekdays=[0],
            start_time=datetime.strptime("08:00", "%H:%M").time(),
            end_time=datetime.strptime("09:00", "%H:%M").time(),
            timezone="Asia/Seoul",
            playlist_id=playlist_id,
            volume=25,
            is_enabled=True,
        )
        session.add(schedule)
        session.commit()

    seoul = ZoneInfo("Asia/Seoul")
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, tzinfo=seoul), session)
    playing = player.status()
    assert playing["playback_state"] == "playing"
    assert playing["current_track"]["title"] == "Scheduled Mix Song"
    assert playing["volume"] == 25

    with app.state.testing_session() as session:
        running_event = session.scalar(select(PlaybackEvent))
        assert running_event is not None
        assert running_event.result == "RUNNING"

    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 9, 0, tzinfo=seoul), session)
    assert player.status()["playback_state"] == "stopped"
    with app.state.testing_session() as session:
        completed_event = session.scalar(select(PlaybackEvent))
        assert completed_event.result == "COMPLETED"
        assert completed_event.ended_at is not None


def test_schedule_writes_require_admin_and_csrf() -> None:
    playlist_id = add_active_playlist()
    payload = {
        "name": "Protected Schedule",
        "weekdays": [0],
        "start_time": "08:00",
        "end_time": "09:00",
        "playlist_id": str(playlist_id),
    }

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            student_create = await student.post(
                "/api/schedules",
                headers={"X-CSRF-Token": student_csrf},
                json=payload,
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post("/api/schedules", json=payload)
        return student_create, no_csrf

    student_create, no_csrf = run(scenario())
    assert student_create.status_code == 403
    assert no_csrf.status_code == 403


class FakeMpdClient:
    def __init__(self, state: dict, fail_connect: bool = False) -> None:
        self.state = state
        self.fail_connect = fail_connect
        self.timeout = None
        self.idletimeout = None

    def connect(self, host, port):
        if self.fail_connect:
            raise OSError("offline")
        self.state["connected_to"] = (host, port)

    def password(self, password):
        self.state["password"] = password

    def close(self):
        pass

    def disconnect(self):
        pass

    def update(self):
        self.state["updated"] = True

    def clear(self):
        self.state["playlist"] = []
        self.state["song"] = 0

    def add(self, uri):
        self.state.setdefault("playlist", []).append(uri)

    def play(self):
        self.state["state"] = "play"

    def pause(self, value):
        self.state["state"] = "pause" if value else "play"

    def stop(self):
        self.state["state"] = "stop"

    def next(self):
        playlist = self.state.get("playlist", [])
        if playlist:
            self.state["song"] = (self.state.get("song", 0) + 1) % len(playlist)

    def setvol(self, volume):
        self.state["volume"] = int(volume)

    def status(self):
        return {
            "state": self.state.get("state", "stop"),
            "song": str(self.state.get("song", 0)),
            "elapsed": "12.7",
            "duration": "180.0",
            "volume": str(self.state.get("volume", 30)),
        }

    def playlistinfo(self):
        return [
            {
                "file": uri,
                "title": Path(uri).stem,
                "artist": "MPD Artist",
                "duration": "180.0",
                "pos": str(index),
                "id": str(index + 1),
            }
            for index, uri in enumerate(self.state.get("playlist", []))
        ]

    def currentsong(self):
        playlist = self.playlistinfo()
        return playlist[self.state.get("song", 0)] if playlist else {}


def test_mpd_player_loads_local_files_and_translates_status(tmp_path) -> None:
    music_root = tmp_path / "music"
    music_root.mkdir()
    first_path = music_root / "first.mp3"
    second_path = music_root / "nested" / "second.ogg"
    second_path.parent.mkdir()
    first_path.touch()
    second_path.touch()
    state = {"playlist": [], "state": "stop", "song": 0, "volume": 30}
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, music_root),
        client_factory=lambda: FakeMpdClient(state),
    )

    mpd_player.load_playlist(
        [
            PlayerTrack("1", "First", "Artist", 180, str(first_path)),
            PlayerTrack("2", "Second", "Artist", 180, str(second_path)),
        ]
    )
    mpd_player.set_volume(42)
    playing = mpd_player.play()
    mpd_player.next()
    paused = mpd_player.pause()

    assert state["connected_to"] == ("127.0.0.1", 6600)
    assert state["playlist"] == ["first.mp3", "nested/second.ogg"]
    assert playing["playback_state"] == "playing"
    assert playing["volume"] == 42
    assert paused["playback_state"] == "paused"
    assert paused["current_track"]["title"] == "second"
    assert paused["backend"] == "mpd"


def test_mpd_player_rejects_media_outside_music_root(tmp_path) -> None:
    music_root = tmp_path / "music"
    music_root.mkdir()
    outside = tmp_path / "outside.mp3"
    state = {"playlist": []}
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, music_root),
        client_factory=lambda: FakeMpdClient(state),
    )

    with pytest.raises(PlayerConfigurationError):
        mpd_player.load_playlist(
            [PlayerTrack("1", "Outside", "Artist", 180, str(outside))]
        )


def test_mpd_connection_failure_is_reported_as_service_unavailable(tmp_path) -> None:
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, tmp_path),
        client_factory=lambda: FakeMpdClient({}, fail_connect=True),
    )
    player.use_backend(mpd_player, "mpd")

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            status_response = await student.get("/api/player/status")
            health_response = await student.get("/api/player/health")
            return status_response, health_response

    status_response, health_response = run(scenario())
    assert status_response.status_code == 503
    assert health_response.status_code == 200
    assert health_response.json() == {
        "backend": "mpd",
        "connected": False,
        "connection": "offline",
    }


def test_schedule_records_mpd_failure_only_once_per_time_slot() -> None:
    playlist_id = add_active_playlist("Offline MPD Mix")
    with app.state.testing_session() as session:
        session.add(
            Schedule(
                name="Offline Slot",
                weekdays=[0],
                start_time=datetime.strptime("08:00", "%H:%M").time(),
                end_time=datetime.strptime("09:00", "%H:%M").time(),
                timezone="Asia/Seoul",
                playlist_id=playlist_id,
                volume=25,
                is_enabled=True,
            )
        )
        session.commit()

    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, Path("media").resolve()),
        client_factory=lambda: FakeMpdClient({}, fail_connect=True),
    )
    player.use_backend(mpd_player, "mpd")
    now = datetime(2026, 10, 26, 8, 30, tzinfo=ZoneInfo("Asia/Seoul"))
    with app.state.testing_session() as session:
        schedule_runner.evaluate(now, session)
    with app.state.testing_session() as session:
        schedule_runner.evaluate(now, session)
    with app.state.testing_session() as session:
        events = session.scalars(select(PlaybackEvent)).all()
        assert len(events) == 1
        assert events[0].result == "FAILED"
        assert events[0].error_code == "PlayerConnectionError"


def test_admin_control_requires_csrf_and_creates_audit_log() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "admin@example.com", "admin-password")
            without_csrf = await client.post(
                "/api/player/control", json={"action": "play"}
            )
            with_csrf = await client.post(
                "/api/player/control",
                json={"action": "play"},
                headers={"X-CSRF-Token": csrf_token},
            )
            return without_csrf, with_csrf

    without_csrf, with_csrf = run(scenario())
    assert without_csrf.status_code == 403
    assert with_csrf.status_code == 200

    with app.state.testing_session() as session:
        audit_log = session.scalar(select(ControlAuditLog))
        assert audit_log is not None
        assert audit_log.action == "player.play"


@pytest.mark.parametrize("volume", [-1, 101])
def test_invalid_volume_is_rejected(volume: int) -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            csrf_token = await login(client, "admin@example.com", "admin-password")
            return await client.put(
                "/api/player/volume",
                json={"volume": volume},
                headers={"X-CSRF-Token": csrf_token},
            )

    assert run(scenario()).status_code == 422


def test_admin_can_play_playlist_immediately_and_empty_playlist_is_rejected() -> None:
    track_id = add_track("Instant Song", MediaStatus.READY)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            empty_created = await admin.post(
                "/api/playlists",
                headers={"X-CSRF-Token": csrf},
                json={"name": "Empty Mix"},
            )
            ready_created = await admin.post(
                "/api/playlists",
                headers={"X-CSRF-Token": csrf},
                json={"name": "Instant Mix"},
            )
            ready_id = ready_created.json()["id"]
            await admin.put(
                f"/api/playlists/{ready_id}/items",
                headers={"X-CSRF-Token": csrf},
                json={"track_ids": [str(track_id)]},
            )
            empty_play = await admin.post(
                f"/api/playlists/{empty_created.json()['id']}/play",
                headers={"X-CSRF-Token": csrf},
            )
            no_csrf = await admin.post(f"/api/playlists/{ready_id}/play")
            played = await admin.post(
                f"/api/playlists/{ready_id}/play",
                headers={"X-CSRF-Token": csrf},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            student_play = await student.post(
                f"/api/playlists/{ready_id}/play",
                headers={"X-CSRF-Token": student_csrf},
            )
        return empty_play, no_csrf, student_play, played

    empty_play, no_csrf, student_play, played = run(scenario())
    assert empty_play.status_code == 409
    assert no_csrf.status_code == 403
    assert student_play.status_code == 403
    assert played.status_code == 200
    assert played.json()["playback_state"] == "playing"
    assert played.json()["current_track"]["title"] == "Instant Song"

    with app.state.testing_session() as session:
        audit = session.scalar(
            select(ControlAuditLog).where(ControlAuditLog.action == "playlist.play")
        )
        assert audit is not None


def test_player_play_loads_active_playlist_and_resolves_tagless_uuid_title(
    tmp_path,
) -> None:
    music_root = tmp_path / "music"
    music_root.mkdir()
    with app.state.testing_session() as session:
        admin = session.scalar(select(User).where(User.role == UserRole.ADMIN))
        track = Track(
            title="Tagless Classroom BGM",
            artist_or_channel="AX2 Band",
            duration_seconds=95,
            media_status=MediaStatus.READY,
        )
        session.add(track)
        session.flush()
        audio_file = music_root / f"{track.id}.mp3"
        audio_file.touch()
        track.media_path = str(audio_file)
        playlist = Playlist(name="Active WSL Mix", is_active=True, created_by=admin.id)
        playlist.items = [PlaylistItem(track=track, position=1)]
        session.add(playlist)
        session.commit()
        expected_uri = f"{track.id}.mp3"

    class TaglessMpdClient(FakeMpdClient):
        def playlistinfo(self):
            return [
                {
                    "file": uri,
                    "duration": "95.0",
                    "pos": str(index),
                    "id": str(index + 1),
                }
                for index, uri in enumerate(self.state.get("playlist", []))
            ]

    state = {"playlist": [], "state": "stop", "song": 0, "volume": 30}
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, music_root),
        client_factory=lambda: TaglessMpdClient(state),
    )
    player.use_backend(mpd_player, "mpd")

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            return await admin.post(
                "/api/player/control",
                headers={"X-CSRF-Token": csrf},
                json={"action": "play"},
            )

    response = run(scenario())
    assert response.status_code == 200
    body = response.json()
    assert state["playlist"] == [expected_uri]
    assert body["playback_state"] == "playing"
    assert body["current_track"]["title"] == "Tagless Classroom BGM"
    assert body["current_track"]["artist"] == "AX2 Band"


def test_admin_can_directly_upload_authorized_audio(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=87),
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            student_attempt = await student.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": student_csrf},
                data={
                    "title": "Blocked BGM",
                    "rights_confirmed": "true",
                    "rights_note": "CC0",
                },
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post(
                "/api/media/direct-upload",
                data={
                    "title": "No CSRF BGM",
                    "rights_confirmed": "true",
                    "rights_note": "CC0",
                },
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            no_rights = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "title": "Unconfirmed BGM",
                    "rights_confirmed": "false",
                    "rights_note": "CC0",
                },
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            uploaded = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "title": "Classroom Direct BGM",
                    "artist_or_channel": "AX2 Studio",
                    "rights_confirmed": "true",
                    "rights_note": "직접 제작 무료 음원",
                },
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            duplicate = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "title": "Duplicate Direct BGM",
                    "rights_confirmed": "true",
                    "rights_note": "직접 제작 무료 음원",
                },
                files={"file": ("bgm-copy.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            ready_tracks = await admin.get("/api/tracks")
            return student_attempt, no_csrf, no_rights, uploaded, duplicate, ready_tracks

    student_attempt, no_csrf, no_rights, uploaded, duplicate, ready_tracks = run(
        scenario()
    )
    assert student_attempt.status_code == 403
    assert no_csrf.status_code == 403
    assert no_rights.status_code == 422
    assert uploaded.status_code == 200
    assert uploaded.json()["status"] == "READY"
    assert uploaded.json()["duration_seconds"] == 87
    assert duplicate.status_code == 409
    assert [item["title"] for item in ready_tracks.json()] == ["Classroom Direct BGM"]

    with app.state.testing_session() as session:
        tracks = session.scalars(select(Track)).all()
        assert len(tracks) == 1
        audit = session.scalar(
            select(ControlAuditLog).where(
                ControlAuditLog.action == "media.direct_upload"
            )
        )
        assert audit is not None


def test_dashboard_pages_redirect_by_authentication_and_role() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as anon:
            anon_admin = await anon.get("/admin")
            anon_student = await anon.get("/student")
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            student_admin = await student.get("/admin")
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            admin_student = await admin.get("/student")
        return anon_admin, anon_student, student_admin, admin_student

    anon_admin, anon_student, student_admin, admin_student = run(scenario())
    assert anon_admin.status_code == 303
    assert anon_admin.headers["location"] == "/login"
    assert anon_student.status_code == 303
    assert anon_student.headers["location"] == "/login"
    assert student_admin.status_code == 303
    assert student_admin.headers["location"] == "/student"
    assert admin_student.status_code == 303
    assert admin_student.headers["location"] == "/admin"


def test_audio_loudness_normalizer_two_pass_and_fallback(tmp_path, monkeypatch) -> None:
    calls: list[list[str]] = []

    class FakeCompleted:
        def __init__(self, returncode=0, stderr=""):
            self.returncode = returncode
            self.stderr = stderr
            self.stdout = ""

    sample_json = """
    {
      "input_i" : "-21.40",
      "input_tp" : "-2.10",
      "input_lra" : "6.80",
      "input_thresh" : "-31.60",
      "target_offset" : "0.25"
    }
    """

    def fake_run(command, **kwargs):
        calls.append(command)
        if "-f" in command and "null" in command:
            return FakeCompleted(0, sample_json)
        Path(command[-1]).write_bytes(b"normalized-mp3-bytes")
        return FakeCompleted(0, "")

    monkeypatch.setattr(media_service.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(media_service.subprocess, "run", fake_run)

    source = tmp_path / "in.mp3"
    source.write_bytes(b"raw")
    dest = tmp_path / "out.mp3"

    normalizer = AudioLoudnessNormalizer()
    normalizer.normalize(
        source, dest, ".mp3", apply_loudnorm=True, title="Morning Song", artist="AX2"
    )

    assert len(calls) == 2
    assert "print_format=json" in calls[0][calls[0].index("-af") + 1]
    pass2_filter = calls[1][calls[1].index("-af") + 1]
    assert "measured_I=-21.40" in pass2_filter
    assert "linear=true" in pass2_filter
    assert "title=Morning Song" in calls[1]
    assert "artist=AX2" in calls[1]
    assert dest.read_bytes() == b"normalized-mp3-bytes"
    assert (
        AudioLoudnessNormalizer.parse_measurements('{"input_i":"-inf","input_tp":"-inf","input_lra":"0","input_thresh":"-inf","target_offset":"0"}')
        is None
    )


def test_admin_can_download_approved_track_via_ytdlp_and_recovers_on_error(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=215),
    )

    recorded_calls: list[dict] = []

    def fake_download(youtube_url, output_path, **kwargs):
        recorded_calls.append({"youtube_url": youtube_url, **kwargs})
        if kwargs.get("title") == "Failing Song":
            raise MediaProcessingError("network failure")
        Path(output_path).write_bytes(b"ytdlp-normalized-mp3")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_to_mp3", fake_download
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            good_req = await create_student_request(
                student, student_csrf, video_id="dQw4w9WgXcQ", title="Good Song"
            )
            fail_req = await create_student_request(
                student, student_csrf, video_id="9bZkp7q19f0", title="Failing Song"
            )

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            good_approved = await approve_request(admin, admin_csrf, good_req["id"])
            fail_approved = await approve_request(admin, admin_csrf, fail_req["id"])

            monkeypatch.setenv("YTDLP_ENABLED", "false")
            disabled = await admin.post(
                "/api/media/ytdlp",
                headers={"X-CSRF-Token": admin_csrf},
                json={
                    "track_id": good_approved["track_id"],
                    "rights_confirmed": True,
                    "rights_note": "허가 확인",
                    "apply_loudnorm": True,
                },
            )
            monkeypatch.setenv("YTDLP_ENABLED", "true")

            succeeded = await admin.post(
                "/api/media/ytdlp",
                headers={"X-CSRF-Token": admin_csrf},
                json={
                    "track_id": good_approved["track_id"],
                    "apply_loudnorm": True,
                },
            )
            failed = await admin.post(
                "/api/media/ytdlp",
                headers={"X-CSRF-Token": admin_csrf},
                json={
                    "track_id": fail_approved["track_id"],
                    "apply_loudnorm": True,
                },
            )
            return good_approved, fail_approved, disabled, succeeded, failed

    good_approved, fail_approved, disabled, succeeded, failed = run(scenario())
    assert disabled.status_code == 503
    assert succeeded.status_code == 200
    assert succeeded.json()["status"] == "READY"
    assert succeeded.json()["loudnorm_applied"] is True
    assert succeeded.json()["duration_seconds"] == 215
    assert failed.status_code == 503
    assert recorded_calls[0]["apply_loudnorm"] is True

    with app.state.testing_session() as session:
        good_track = session.get(Track, UUID(good_approved["track_id"]))
        fail_track = session.get(Track, UUID(fail_approved["track_id"]))
        assert good_track is not None and good_track.media_status == MediaStatus.READY
        assert (
            fail_track is not None
            and fail_track.media_status == MediaStatus.PENDING_ACQUISITION
        )
        audit = session.scalar(
            select(ControlAuditLog).where(
                ControlAuditLog.action == "media.ytdlp_download"
            )
        )
        assert audit is not None
        assert audit.payload["loudnorm_applied"] is True


def test_admin_direct_ytdlp_and_upload_loudnorm(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=140),
    )

    def fake_download(youtube_url, output_path, **kwargs):
        Path(output_path).write_bytes(b"direct-ytdlp-mp3-bytes")

    def fake_normalize(input_path, output_path, extension, **kwargs):
        Path(output_path).write_bytes(b"uploaded-then-normalized")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_to_mp3", fake_download
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            direct_ytdlp = await admin.post(
                "/api/media/direct-ytdlp",
                headers={"X-CSRF-Token": csrf},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Direct YouTube BGM",
                    "artist_or_channel": "Classroom Channel",
                    "rights_confirmed": True,
                    "rights_note": "허가 음원",
                    "apply_loudnorm": True,
                },
            )
            duplicate_ytdlp = await admin.post(
                "/api/media/direct-ytdlp",
                headers={"X-CSRF-Token": csrf},
                json={
                    "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "title": "Direct YouTube BGM",
                    "rights_confirmed": True,
                    "rights_note": "허가 음원",
                    "apply_loudnorm": True,
                },
            )
            normalized_upload = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": csrf},
                data={
                    "title": "Normalized Local BGM",
                    "rights_confirmed": "true",
                    "rights_note": "직접 제작",
                    "apply_loudnorm": "true",
                },
                files={"file": ("local.mp3", b"raw-local-bytes", "audio/mpeg")},
            )
            return direct_ytdlp, duplicate_ytdlp, normalized_upload

    direct_ytdlp, duplicate_ytdlp, normalized_upload = run(scenario())
    assert direct_ytdlp.status_code == 200
    assert direct_ytdlp.json()["loudnorm_applied"] is True
    assert duplicate_ytdlp.status_code == 409
    assert normalized_upload.status_code == 200
    assert normalized_upload.json()["loudnorm_applied"] is True
    with app.state.testing_session() as session:
        uploaded_track = session.get(Track, UUID(normalized_upload.json()["track_id"]))
        assert uploaded_track is not None
        assert Path(uploaded_track.media_path).read_bytes() == b"uploaded-then-normalized"
