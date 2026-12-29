import asyncio
from collections.abc import Generator
from datetime import datetime
import hashlib
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError, OperationalError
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
from backend.app.services import youtube_search
from backend.app.services.media import (
    AudioLoudnessNormalizer,
    MediaInspection,
    MediaProcessingError,
    cleanup_stale_temp_files,
)
from backend.app.services.login_security import login_attempt_limiter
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
    login_attempt_limiter.reset()
    yield
    player.use_fake()
    login_attempt_limiter.reset()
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


def test_student_request_through_scheduled_playback(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=120),
    )

    async def configure():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, csrf, title="Integration Track")

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": csrf}
            approved = await approve_request(admin, csrf, created["id"])
            track_id = approved["track_id"]
            uploaded = await admin.post("/api/media/upload", headers=headers, data={
                "track_id": track_id, "rights_confirmed": "true", "rights_note": "Test fixture",
            }, files={"file": ("integration.mp3", b"fixture audio", "audio/mpeg")})
            assert uploaded.status_code == 200, uploaded.text
            assert uploaded.json()["status"] == "READY"
            playlist = await admin.post("/api/playlists", headers=headers, json={"name": "Integration Mix"})
            assert playlist.status_code == 201, playlist.text
            playlist_id = playlist.json()["id"]
            ordered = await admin.put(
                f"/api/playlists/{playlist_id}/items", headers=headers, json={"track_ids": [track_id]},
            )
            assert ordered.status_code == 200, ordered.text
            activated = await admin.post(f"/api/playlists/{playlist_id}/activate", headers=headers)
            assert activated.status_code == 200, activated.text
            schedule = await admin.post("/api/schedules", headers=headers, json={
                "name": "Integration Schedule", "weekdays": [0], "start_time": "08:00",
                "end_time": "09:00", "timezone": "Asia/Seoul", "playlist_id": playlist_id,
                "volume": 25, "is_enabled": True,
            })
            assert schedule.status_code == 201, schedule.text
            return track_id

    track_id = run(configure())
    started = datetime(2026, 10, 26, 8, 0, tzinfo=ZoneInfo("Asia/Seoul"))
    for tick, expected_state, expected_volume in [
        (started, "playing", 25),
        (started.replace(minute=59, second=58), "playing", 10),
        (started.replace(hour=9), "stopped", 25),
    ]:
        with app.state.testing_session() as session:
            schedule_runner.evaluate(tick, session)
        state = player.status()
        assert state["playback_state"] == expected_state
        assert state["volume"] == expected_volume
        if expected_state == "playing":
            assert state["current_track"]["id"] == track_id
    with app.state.testing_session() as session:
        event = session.scalar(select(PlaybackEvent))
        assert str(event.track_id) == track_id
        assert event.result == "COMPLETED"

def test_emergency_stop_blocks_admin_and_scheduled_play_and_is_private(monkeypatch) -> None:
    scheduler_calls = []
    monkeypatch.setattr(schedule_runner, "_evaluate", lambda now, db: scheduler_calls.append(now))
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            for path in ("/api/player/operations", "/api/player/operations/history"):
                assert (await student.get(path)).status_code == 403
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            token = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": token}
            assert (await admin.put("/api/player/emergency", json={"enabled": True})).status_code == 403
            player.play()
            stop = await admin.put("/api/player/emergency", headers=headers, json={"enabled": True})
            assert stop.json() == {"emergency_stopped": True}
            assert player.status()["playback_state"] == "stopped"
            blocked = await admin.post("/api/player/control", headers=headers, json={"action": "play"})
            assert blocked.status_code == 409
            now = datetime.now(ZoneInfo("Asia/Seoul"))
            with app.state.testing_session() as session:
                schedule_runner.evaluate(now, session)
            assert scheduler_calls == []
            history = (await admin.get("/api/player/operations/history")).json()["controls"]
            assert history[0]["action"] == "player.emergency_stop"
            assert set(history[0]) == {"action", "at"}
            release = await admin.put("/api/player/emergency", headers=headers, json={"enabled": False})
            assert release.json() == {"emergency_stopped": False}
            assert player.status()["playback_state"] == "stopped"
            with app.state.testing_session() as session:
                schedule_runner.evaluate(now, session)
            assert scheduler_calls == [now]
    run(scenario())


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


def test_student_registration_requires_admin_approval() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            registered = await client.post(
                "/api/auth/register",
                json={"name": "New Student", "email": "new@example.com", "password": "new-password"},
            )
            before_approval = await client.post(
                "/api/auth/login",
                json={"email": "new@example.com", "password": "new-password"},
            )
            admin_csrf = await login(client, "admin@example.com", "admin-password")
            pending = await client.get("/api/users/pending")
            approved = await client.post(
                f"/api/users/{pending.json()[0]['id']}/approve",
                headers={"X-CSRF-Token": admin_csrf},
            )
            await client.post("/api/auth/logout", headers={"X-CSRF-Token": admin_csrf})
            after_approval = await client.post(
                "/api/auth/login",
                json={"email": "new@example.com", "password": "new-password"},
            )
            return registered, before_approval, pending, approved, after_approval

    registered, before, pending, approved, after = run(scenario())
    assert registered.status_code == 201
    assert before.status_code == 403
    assert before.json()["detail"] == "가입 신청이 관리자 승인 대기 중입니다."
    assert pending.status_code == 200
    assert pending.json()[0]["email"] == "new@example.com"
    assert approved.status_code == 200
    assert after.status_code == 200


def test_student_cannot_view_pending_registrations() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await login(client, "student@example.com", "student-password")
            return await client.get("/api/users/pending")

    assert run(scenario()).status_code == 403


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


def test_repeated_login_failures_are_rate_limited(monkeypatch) -> None:
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("LOGIN_WINDOW_SECONDS", "60")

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = []
            for _ in range(3):
                responses.append(
                    await client.post(
                        "/api/auth/login",
                        json={
                            "email": "student@example.com",
                            "password": "wrong-password",
                        },
                    )
                )
            return responses

    first, second, blocked = run(scenario())
    assert first.status_code == 401
    assert second.status_code == 401
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]


def test_inactive_user_cannot_login() -> None:
    with app.state.testing_session() as session:
        student = session.scalar(
            select(User).where(User.email == "student@example.com")
        )
        student.is_active = False
        session.commit()

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/api/auth/login",
                json={
                    "email": "student@example.com",
                    "password": "student-password",
                },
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
    assert 'id="operations-menu"' in dashboard.text
    assert 'id="volume-number"' in dashboard.text
    assert "마지막 확인:" not in dashboard.text
    assert logout.status_code == 200
    assert after_logout.status_code == 401


def test_anonymous_user_cannot_read_player_status() -> None:
    assert run(get("/api/player/status")).status_code == 401


def test_student_can_search_youtube_and_results_are_cleaned_and_reused(monkeypatch) -> None:
    calls = []

    def fake_entries(query: str) -> list[dict]:
        calls.append(query)
        return [
            {"id": "dQw4w9WgXcQ", "title": " Song ", "channel": "Channel", "duration": 213.0},
            {"id": "jNQXAC9IVRw", "title": "Live now", "live_status": "is_live"},
            {"id": "UC-not-a-video-id", "title": "Channel result"},
            {"id": "BzYnNdJhZQw", "title": None},
        ]

    monkeypatch.setattr(youtube_search, "_fetch_entries", fake_entries)
    youtube_search._cached_search.cache_clear()

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            anonymous = await client.post("/api/media/youtube-search", json={"query": "song"})
            csrf = await login(client, "student@example.com", "student-password")
            no_csrf = await client.post("/api/media/youtube-search", json={"query": "song"})
            headers = {"X-CSRF-Token": csrf}
            first = await client.post(
                "/api/media/youtube-search", headers=headers, json={"query": "My  Song"}
            )
            again = await client.post(
                "/api/media/youtube-search", headers=headers, json={"query": " my song "}
            )
            too_long = await client.post(
                "/api/media/youtube-search", headers=headers, json={"query": "a" * 101}
            )
            monkeypatch.setenv("YTDLP_ENABLED", "false")
            disabled = await client.post(
                "/api/media/youtube-search", headers=headers, json={"query": "my song"}
            )
        return anonymous, no_csrf, first, again, too_long, disabled

    anonymous, no_csrf, first, again, too_long, disabled = run(scenario())
    youtube_search._cached_search.cache_clear()
    assert anonymous.status_code == 401
    assert no_csrf.status_code == 403
    assert first.status_code == 200
    assert first.json() == {
        "items": [
            {
                "video_id": "dQw4w9WgXcQ",
                "title": "Song",
                "channel": "Channel",
                "duration_seconds": 213,
            }
        ]
    }
    assert again.json() == first.json()
    assert calls == ["my song"]
    assert too_long.status_code == 422
    assert disabled.status_code == 503


def test_failed_youtube_search_is_not_remembered(monkeypatch) -> None:
    attempts = []

    def flaky(query: str) -> list[dict]:
        attempts.append(query)
        if len(attempts) == 1:
            raise youtube_search.SearchUnavailable
        return [{"id": "dQw4w9WgXcQ", "title": "Song"}]

    monkeypatch.setattr(youtube_search, "_fetch_entries", flaky)
    youtube_search._cached_search.cache_clear()
    with pytest.raises(youtube_search.SearchUnavailable):
        youtube_search.search_videos("song")
    assert [item["video_id"] for item in youtube_search.search_videos("song")] == ["dQw4w9WgXcQ"]
    youtube_search._cached_search.cache_clear()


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


def test_only_admin_dashboard_rejects_the_other_role() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            student_to_admin = await student.get("/admin")

        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            admin_to_student = await admin.get("/student")
        return student_to_admin, admin_to_student

    student_to_admin, admin_to_student = run(scenario())
    assert student_to_admin.status_code == 403
    assert admin_to_student.status_code == 200
    assert 'href="/admin"' in admin_to_student.text
    assert 'id="admin-menu"' in admin_to_student.text
    assert 'href="/admin#requests"' in admin_to_student.text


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
    assert 'id="admin-menu"' not in dashboard.text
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


def test_student_can_cancel_only_own_pending_request() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as other:
            other_csrf = await login(other, "another@example.com", "another-password")
            forbidden = await other.delete(
                f"/api/requests/{created['id']}",
                headers={"X-CSRF-Token": other_csrf},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await login(student, "student@example.com", "student-password")
            cancelled = await student.delete(
                f"/api/requests/{created['id']}",
                headers={"X-CSRF-Token": csrf},
            )
            remaining = await student.get("/api/requests/me")
        return forbidden, cancelled, remaining

    forbidden, cancelled, remaining = run(scenario())
    assert forbidden.status_code == 404
    assert cancelled.status_code == 204
    assert remaining.json() == []


def test_same_track_requests_are_grouped_and_one_student_can_cancel() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as first:
            first_csrf = await login(first, "student@example.com", "student-password")
            first_request = await create_student_request(first, first_csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as second:
            second_csrf = await login(second, "another@example.com", "another-password")
            second_request = await create_student_request(second, second_csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            grouped_before = await admin.get("/api/requests")
        async with AsyncClient(transport=transport, base_url="http://test") as first:
            first_csrf = await login(first, "student@example.com", "student-password")
            cancelled = await first.delete(
                f"/api/requests/{first_request['id']}",
                headers={"X-CSRF-Token": first_csrf},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            await login(admin, "admin@example.com", "admin-password")
            grouped_after = await admin.get("/api/requests")
        return second_request, grouped_before, cancelled, grouped_after

    second_request, grouped_before, cancelled, grouped_after = run(scenario())
    assert second_request["status"] == "PENDING"
    assert len(grouped_before.json()) == 1
    assert grouped_before.json()[0]["request_count"] == 2
    assert {item["email"] for item in grouped_before.json()[0]["requesters"]} == {
        "student@example.com",
        "another@example.com",
    }
    assert cancelled.status_code == 204
    assert grouped_after.json()[0]["request_count"] == 1


def test_student_can_like_and_unlike_without_requesting_again() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as owner,
            AsyncClient(transport=transport, base_url="http://test") as fan,
            AsyncClient(transport=transport, base_url="http://test") as admin,
        ):
            owner_csrf = await login(owner, "student@example.com", "student-password")
            fan_csrf = await login(fan, "another@example.com", "another-password")
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            created = await create_student_request(owner, owner_csrf)
            before = (await fan.get("/api/requests/community")).json()[0]
            url = f"/api/requests/tracks/{before['track_id']}/like"
            fan_headers = {"X-CSRF-Token": fan_csrf}
            no_csrf = await fan.put(url)
            liked = [await fan.put(url, headers=fan_headers) for _ in range(2)]
            # 신청한 사람이 좋아요까지 눌러도 한 명으로 셈
            owner_like = await owner.put(url, headers={"X-CSRF-Token": owner_csrf})
            mine = await fan.get("/api/requests/me")
            await approve_request(admin, admin_csrf, created["id"])
            unliked = await fan.delete(url, headers=fan_headers)
            liked_after_approval = await fan.put(url, headers=fan_headers)
            after = (await fan.get("/api/requests/community")).json()[0]
            admin_view = (await admin.get("/api/requests")).json()[0]
            admin_like = await admin.put(url, headers={"X-CSRF-Token": admin_csrf})
            unknown = await fan.put(
                "/api/requests/tracks/00000000-0000-0000-0000-000000000000/like",
                headers=fan_headers,
            )
        return (
            before, no_csrf, liked, owner_like, mine, unliked,
            liked_after_approval, after, admin_view, admin_like, unknown,
        )

    (
        before, no_csrf, liked, owner_like, mine, unliked,
        liked_after_approval, after, admin_view, admin_like, unknown,
    ) = run(scenario())
    assert (before["like_count"], before["liked_by_me"]) == (1, False)
    assert no_csrf.status_code == 403
    for response in liked:
        assert response.status_code == 200
        assert response.json() == {
            "track_id": before["track_id"], "like_count": 2, "liked_by_me": True,
        }
    assert owner_like.json()["like_count"] == 2
    assert mine.json() == []
    assert (unliked.json()["like_count"], unliked.json()["liked_by_me"]) == (1, False)
    assert liked_after_approval.json()["like_count"] == 2
    assert after["status"] == "APPROVED"
    assert (after["like_count"], after["request_count"]) == (2, 1)
    assert (after["liked_by_me"], after["requested_by_me"]) == (True, False)
    assert (admin_view["like_count"], admin_view["request_count"]) == (2, 1)
    assert admin_like.json()["like_count"] == 3
    assert unknown.status_code == 404


def test_rejected_request_does_not_count_or_accept_likes() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as student,
            AsyncClient(transport=transport, base_url="http://test") as admin,
        ):
            csrf = await login(student, "student@example.com", "student-password")
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            created = await create_student_request(student, csrf)
            track_id = (await student.get("/api/requests/community")).json()[0]["track_id"]
            await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "REJECT", "reject_reason": "수업에 맞지 않음"},
            )
            like = await student.put(
                f"/api/requests/tracks/{track_id}/like", headers={"X-CSRF-Token": csrf}
            )
            admin_view = (await admin.get("/api/requests")).json()[0]
        return like, admin_view

    like, admin_view = run(scenario())
    assert like.status_code == 404
    assert admin_view["like_count"] == 0


def test_student_can_join_community_request_without_exposing_students() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as first:
            csrf = await login(first, "student@example.com", "student-password")
            await create_student_request(first, csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as second:
            csrf = await login(second, "another@example.com", "another-password")
            before = await second.get("/api/requests/community")
            joined = await second.post(
                f"/api/requests/tracks/{before.json()[0]['track_id']}/join",
                headers={"X-CSRF-Token": csrf},
            )
            after = await second.get("/api/requests/community")
            repeated = await second.post(
                f"/api/requests/tracks/{before.json()[0]['track_id']}/join",
                headers={"X-CSRF-Token": csrf},
            )
            return before, joined, after, repeated

    before, joined, after, repeated = run(scenario())
    assert before.status_code == 200
    assert before.json()[0]["requested_by_me"] is False
    assert "requesters" not in before.json()[0]
    assert "requester_email" not in before.json()[0]
    assert joined.status_code == 201
    assert after.json()[0]["request_count"] == 2
    assert after.json()[0]["requested_by_me"] is True
    assert repeated.status_code == 409


def test_admin_review_applies_to_all_pending_requests_for_same_track() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as first:
            csrf = await login(first, "student@example.com", "student-password")
            await create_student_request(first, csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as second:
            csrf = await login(second, "another@example.com", "another-password")
            await create_student_request(second, csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            grouped = await admin.get("/api/requests")
            return await admin.post(
                f"/api/requests/{grouped.json()[0]['id']}/review",
                headers={"X-CSRF-Token": csrf},
                json={"decision": "APPROVE"},
            )

    response = run(scenario())
    assert response.status_code == 200
    assert response.json()["request_count"] == 2
    with app.state.testing_session() as session:
        statuses = list(session.scalars(select(SongRequest.status)))
        assert statuses == [RequestStatus.APPROVED, RequestStatus.APPROVED]


def test_approved_request_cannot_be_cancelled() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            await approve_request(admin, admin_csrf, created["id"])
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            return await student.delete(
                f"/api/requests/{created['id']}",
                headers={"X-CSRF-Token": student_csrf},
            )

    assert run(scenario()).status_code == 409


def test_rejected_request_can_be_resubmitted() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            created = await create_student_request(student, student_csrf)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            await admin.post(
                f"/api/requests/{created['id']}/review",
                headers={"X-CSRF-Token": admin_csrf},
                json={"decision": "REJECT", "reject_reason": "다른 버전을 신청해 주세요."},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            resubmitted = await student.post(
                "/api/requests",
                headers={"X-CSRF-Token": student_csrf},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Test Song",
                    "comment": "다시 검토해 주세요.",
                },
            )
            return resubmitted

    response = run(scenario())
    assert response.status_code == 201
    assert response.json()["status"] == "PENDING"
    assert response.json()["reject_reason"] is None


def test_wish_list_is_private_and_converts_to_request() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await login(student, "student@example.com", "student-password")
            created = await student.post(
                "/api/wishlist",
                headers={"X-CSRF-Token": csrf},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Wish Song",
                    "artist_or_channel": "Wish Artist",
                },
            )
        async with AsyncClient(transport=transport, base_url="http://test") as other:
            other_csrf = await login(other, "another@example.com", "another-password")
            other_list = await other.get("/api/wishlist/me")
            other_delete = await other.delete(
                f"/api/wishlist/{created.json()['id']}",
                headers={"X-CSRF-Token": other_csrf},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            csrf = await login(student, "student@example.com", "student-password")
            converted = await student.post(
                f"/api/wishlist/{created.json()['id']}/request",
                headers={"X-CSRF-Token": csrf},
            )
            wish_list = await student.get("/api/wishlist/me")
            requests = await student.get("/api/requests/me")
        return created, other_list, other_delete, converted, wish_list, requests

    created, other_list, other_delete, converted, wish_list, requests = run(scenario())
    assert created.status_code == 201
    assert other_list.json() == []
    assert other_delete.status_code == 404
    assert converted.status_code == 200
    assert wish_list.json() == []
    assert requests.json()[0]["title"] == "Wish Song"


def test_song_request_requires_login_and_csrf() -> None:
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
        async with AsyncClient(transport=transport, base_url="http://test") as anon:
            anonymous = await anon.post(
                "/api/requests",
                headers={"X-CSRF-Token": "anything"},
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "Test Song",
                },
            )
        return no_csrf, anonymous

    no_csrf, anonymous = run(scenario())
    assert no_csrf.status_code == 403
    assert anonymous.status_code == 401


def test_admin_can_request_songs_and_still_approves_them() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://test") as admin,
            AsyncClient(transport=transport, base_url="http://test") as student,
        ):
            csrf = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": csrf}
            await login(student, "student@example.com", "student-password")
            song = {"youtube_url": "https://youtu.be/dQw4w9WgXcQ", "title": "Admin Song"}
            created = await admin.post("/api/requests", headers=headers, json=song)
            mine = (await admin.get("/api/requests/me")).json()
            seen = (await student.get("/api/requests/community")).json()
            review_list = (await admin.get("/api/requests")).json()
            approved = await approve_request(admin, csrf, created.json()["id"])
            wish = await admin.post(
                "/api/wishlist",
                headers=headers,
                json={"youtube_url": "https://youtu.be/9bZkp7q19f0", "title": "Later"},
            )
            converted = await admin.post(
                f"/api/wishlist/{wish.json()['id']}/request", headers=headers
            )
            cancelled = await admin.delete(
                f"/api/requests/{converted.json()['id']}", headers=headers
            )
        return created, mine, seen, review_list, approved, converted, cancelled

    created, mine, seen, review_list, approved, converted, cancelled = run(scenario())
    assert created.status_code == 201
    assert created.json()["status"] == "PENDING"
    assert [item["title"] for item in mine] == ["Admin Song"]
    assert seen[0]["requested_by_me"] is False
    assert review_list[0]["requester_email"] == "admin@example.com"
    assert approved["status"] == "APPROVED"
    assert converted.status_code == 200
    assert cancelled.status_code == 204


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
        media_path = media_api.get_media_root() / track.media_path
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

    with app.state.testing_session() as session:
        track = session.scalar(select(Track).where(Track.title == "Test Song"))
        assert track is not None
        assert track.media_status == MediaStatus.PENDING_ACQUISITION
        assert track.media_path is None
        assert track.sha256 is None
    assert list(Path(media_api.get_media_root()).iterdir()) == []


def test_uploaded_media_is_not_exposed_as_a_public_static_file() -> None:
    response = run(get("/media/private-song.mp3"))
    assert response.status_code == 404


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


def test_admin_media_library_lists_waiting_and_ready_tracks(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=95),
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            waiting = await create_student_request(student, student_csrf, "dQw4w9WgXcQ", "Waiting")
            ready = await create_student_request(student, student_csrf, "9bZkp7q19f0", "Ready")
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            await approve_request(admin, admin_csrf, waiting["id"])
            approved = await approve_request(admin, admin_csrf, ready["id"])
            await admin.post(
                "/api/media/upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "track_id": approved["track_id"],
                    "rights_confirmed": "true",
                    "rights_note": "직접 제작",
                },
                files={"file": ("ready.mp3", b"audio", "audio/mpeg")},
            )
            return await admin.get("/api/media")

    response = run(scenario())
    assert response.status_code == 200
    items = {item["title"]: item for item in response.json()}
    assert items["Waiting"]["status"] == "PENDING_ACQUISITION"
    assert items["Waiting"]["original_filename"] is None
    assert items["Ready"]["status"] == "READY"
    assert items["Ready"]["original_filename"] == "ready.mp3"
    assert items["Ready"]["media_filename"] == f"{items['Ready']['track_id']}.mp3"
    assert items["Ready"]["size_bytes"] == 5
    assert items["Ready"]["rights_note"] == "직접 제작"


def test_media_library_requires_admin() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            await login(student, "student@example.com", "student-password")
            return await student.get("/api/media")

    assert run(scenario()).status_code == 403


def test_duplicate_media_file_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=30),
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            first = await create_student_request(student, student_csrf, "dQw4w9WgXcQ", "First")
            second = await create_student_request(student, student_csrf, "9bZkp7q19f0", "Second")
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            first = await approve_request(admin, admin_csrf, first["id"])
            second = await approve_request(admin, admin_csrf, second["id"])
            for track_id in (first["track_id"], second["track_id"]):
                response = await admin.post(
                    "/api/media/upload",
                    headers={"X-CSRF-Token": admin_csrf},
                    data={
                        "track_id": track_id,
                        "rights_confirmed": "true",
                        "rights_note": "사용 허가 확인",
                    },
                    files={"file": ("same.mp3", b"same-audio", "audio/mpeg")},
                )
            return response

    response = run(scenario())
    assert response.status_code == 409
    assert response.json()["detail"] == "같은 음원 파일이 다른 곡에 이미 등록되어 있습니다."


def test_concurrent_duplicate_commit_conflict_cleans_file(monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=30),
    )
    collision = {"enabled": False}

    def raise_concurrent_unique_conflict(session) -> None:
        if collision["enabled"]:
            collision["enabled"] = False
            raise IntegrityError("concurrent sha256 insert", {}, Exception("duplicate"))

    session_class = app.state.testing_session.class_
    event.listen(session_class, "before_commit", raise_concurrent_unique_conflict)
    try:
        async def scenario():
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as student:
                student_csrf = await login(student, "student@example.com", "student-password")
                created = await create_student_request(student, student_csrf)
            async with AsyncClient(transport=transport, base_url="http://test") as admin:
                admin_csrf = await login(admin, "admin@example.com", "admin-password")
                approved = await approve_request(admin, admin_csrf, created["id"])
                collision["enabled"] = True
                response = await admin.post(
                    "/api/media/upload",
                    headers={"X-CSRF-Token": admin_csrf},
                    data={
                        "track_id": approved["track_id"],
                        "rights_confirmed": "true",
                        "rights_note": "사용 허가 확인",
                    },
                    files={"file": ("race.mp3", b"same-audio", "audio/mpeg")},
                )
                return approved["track_id"], response

        track_id, response = run(scenario())
    finally:
        event.remove(session_class, "before_commit", raise_concurrent_unique_conflict)

    assert response.status_code == 409
    assert response.json()["detail"] == "동시에 등록된 동일 음원이 있어 저장하지 않았습니다."
    with app.state.testing_session() as session:
        track = session.get(Track, UUID(track_id))
        assert track.media_status == MediaStatus.PENDING_ACQUISITION
        assert track.media_path is None
        assert track.sha256 is None
    assert list(Path(media_api.get_media_root()).iterdir()) == []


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
    assert ordered.json()["total_duration_seconds"] == 360

    with app.state.testing_session() as session:
        actions = set(session.scalars(select(ControlAuditLog.action)).all())
        assert "playlist.create" in actions
        assert "playlist.items.update" in actions


def test_admin_can_rename_and_delete_playlist() -> None:
    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": csrf}
            created = await admin.post("/api/playlists", headers=headers, json={"name": "Old"})
            path = f"/api/playlists/{created.json()['id']}"
            edited = await admin.put(path, headers=headers, json={
                "name": "New", "description": "Updated",
            })
            assert edited.status_code == 200
            assert edited.json()["name"] == "New"
            assert edited.json()["description"] == "Updated"
            assert (await admin.delete(path)).status_code == 403
            assert (await admin.delete(path, headers=headers)).status_code == 204
            assert (await admin.get("/api/playlists")).json() == []

    run(scenario())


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


@pytest.mark.parametrize("empty_during_slot", [False, True])
def test_schedule_runner_stops_at_slot_end_or_when_playlist_is_emptied(
    empty_during_slot: bool,
) -> None:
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

    if not empty_during_slot:
        with app.state.testing_session() as session:
            fade_tick = datetime(2026, 10, 26, 8, 59, 54, tzinfo=seoul)
            schedule_runner.evaluate(fade_tick, session)
            assert player.status()["volume"] == 25
            fade_tick = fade_tick.replace(second=56)
            schedule_runner.evaluate(fade_tick, session)
            assert player.status()["volume"] == 20
            fade_tick = fade_tick.replace(second=58)
            schedule_runner.evaluate(fade_tick, session)
            assert player.status()["volume"] == 10
            schedule_runner.evaluate(fade_tick, session)
            assert player.status()["volume"] == 10
            player.stop()
            schedule_runner.evaluate(fade_tick.replace(second=59), session)
            assert player.status()["playback_state"] == "stopped"

    with app.state.testing_session() as session:
        running_event = session.scalar(select(PlaybackEvent))
        assert running_event is not None
        assert running_event.result == "RUNNING"

    with app.state.testing_session() as session:
        if empty_during_slot:
            playlist = session.get(Playlist, playlist_id)
            playlist.items.clear()
            session.commit()
        check_time = datetime(2026, 10, 26, 8, 31 if empty_during_slot else 0, tzinfo=seoul)
        if not empty_during_slot:
            check_time = check_time.replace(hour=9)
        schedule_runner.evaluate(check_time, session)
    assert player.status()["playback_state"] == "stopped"
    # 페이드아웃으로 낮춘 볼륨은 슬롯 종료 후 원래 값으로 돌아와야 함
    assert player.status()["volume"] == 25
    with app.state.testing_session() as session:
        completed_event = session.scalar(select(PlaybackEvent))
        assert completed_event.result == "COMPLETED"
        assert completed_event.ended_at is not None


def add_monday_morning_schedule(playlist_id: UUID, volume: int = 25) -> UUID:
    with app.state.testing_session() as session:
        schedule = Schedule(
            name="Monday Morning",
            weekdays=[0],
            start_time=datetime.strptime("08:00", "%H:%M").time(),
            end_time=datetime.strptime("09:00", "%H:%M").time(),
            timezone="Asia/Seoul",
            playlist_id=playlist_id,
            volume=volume,
            is_enabled=True,
        )
        session.add(schedule)
        session.commit()
        return schedule.id


def test_schedule_volume_edit_applies_to_playing_slot_immediately() -> None:
    schedule_id = add_monday_morning_schedule(add_active_playlist("Live Volume Mix"))
    seoul = ZoneInfo("Asia/Seoul")

    async def edit_volume(volume: int):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            return await admin.patch(
                f"/api/schedules/{schedule_id}",
                headers={"X-CSRF-Token": csrf},
                json={"volume": volume},
            )

    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, tzinfo=seoul), session)
    assert player.status()["volume"] == 25

    assert run(edit_volume(60)).status_code == 200
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, 1, tzinfo=seoul), session)
    state = player.status()
    assert state["playback_state"] == "playing"
    assert state["volume"] == 60

    # 수동으로 바꾼 볼륨은 스케줄 볼륨이 다시 바뀌기 전까지 덮어쓰지 않음
    player.set_volume(45)
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, 2, tzinfo=seoul), session)
    assert player.status()["volume"] == 45

    # 음소거 중에는 적용을 미뤄 음소거가 풀리지 않게 함
    player.set_muted(True)
    assert run(edit_volume(70)).status_code == 200
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, 3, tzinfo=seoul), session)
    assert player.status()["muted"] is True
    player.set_muted(False)
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, 4, tzinfo=seoul), session)
    assert player.status()["volume"] == 70


def test_playing_schedule_cannot_be_deleted_but_played_schedule_can() -> None:
    schedule_id = add_monday_morning_schedule(add_active_playlist("Delete Rule Mix"))
    seoul = ZoneInfo("Asia/Seoul")
    with app.state.testing_session() as session:
        schedule_runner.evaluate(datetime(2026, 10, 26, 8, 30, tzinfo=seoul), session)

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            listed = await admin.get("/api/schedules")
            blocked = await admin.delete(
                f"/api/schedules/{schedule_id}", headers={"X-CSRF-Token": csrf}
            )
            with app.state.testing_session() as session:
                schedule_runner.evaluate(datetime(2026, 10, 26, 9, 0, tzinfo=seoul), session)
            listed_after = await admin.get("/api/schedules")
            deleted = await admin.delete(
                f"/api/schedules/{schedule_id}", headers={"X-CSRF-Token": csrf}
            )
            return listed, blocked, listed_after, deleted

    listed, blocked, listed_after, deleted = run(scenario())
    assert listed.json()[0]["is_playing"] is True
    assert blocked.status_code == 409
    assert "재생 중인 스케줄" in blocked.json()["detail"]
    assert listed_after.json()[0]["is_playing"] is False
    assert deleted.status_code == 204
    with app.state.testing_session() as session:
        assert session.get(Schedule, schedule_id) is None
        history = session.scalars(select(PlaybackEvent)).all()
        assert len(history) == 1
        assert history[0].schedule_id is None
        assert history[0].result == "COMPLETED"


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

    def replay_gain_mode(self, mode):
        self.state["replay_gain_mode"] = mode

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
    first_path = music_root / "df4e94a8-cc11-4f45-a229-1298e62d9967.mp3"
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
            PlayerTrack("1", "First", "Artist", 180, first_path.name),
            PlayerTrack("2", "Second", "Artist", 180, str(second_path)),
        ]
    )
    mpd_player.set_volume(42)
    playing = mpd_player.play()
    mpd_player.next()
    paused = mpd_player.pause()

    assert state["connected_to"] == ("127.0.0.1", 6600)
    assert state["playlist"] == [first_path.name, "nested/second.ogg"]
    assert state["replay_gain_mode"] == "track"
    assert playing["playback_state"] == "playing"
    assert playing["volume"] == 42
    assert paused["playback_state"] == "paused"
    assert paused["current_track"]["title"] == "second"
    assert paused["backend"] == "mpd"


def test_mpd_volume_is_not_capped_by_default(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("MPD_MAX_VOLUME", raising=False)
    state = {"volume": 30}
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, tmp_path),
        client_factory=lambda: FakeMpdClient(state),
    )
    assert mpd_player.set_volume(100)["volume"] == 100


def test_mpd_volume_limit_applies_to_play_set_and_unmute(tmp_path) -> None:
    state = {"volume": 90}
    mpd_player = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, tmp_path, max_volume=45),
        client_factory=lambda: FakeMpdClient(state),
    )

    assert mpd_player.play()["volume"] == 45
    assert mpd_player.set_volume(80)["volume"] == 45
    state["volume"] = 90
    assert mpd_player.set_muted(True)["volume"] == 0
    assert mpd_player.set_muted(False)["volume"] == 45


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


def test_slow_player_backend_does_not_block_other_requests() -> None:
    """An unresponsive MPD must not stall unrelated requests (STEP 07 completion criterion)."""
    import time

    from backend.app.services.player import FakePlayer

    class SlowFakePlayer(FakePlayer):
        def status(self):
            time.sleep(1.0)  # stands in for a blocking MPD socket call near its timeout
            return super().status()

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            await login(client, "student@example.com", "student-password")
            player.use_backend(SlowFakePlayer(), "slow")
            started = time.perf_counter()
            slow = asyncio.create_task(client.get("/api/player/status"))
            await asyncio.sleep(0.05)
            fast = await client.get("/health/live")
            fast_elapsed = time.perf_counter() - started
            slow_response = await slow
            return fast.status_code, fast_elapsed, slow_response.status_code, time.perf_counter() - started

    fast_code, fast_elapsed, slow_code, total = run(scenario())
    assert (fast_code, slow_code) == (200, 200)
    assert total >= 1.0
    assert fast_elapsed < 0.6, f"health check waited {fast_elapsed:.2f}s behind the player call"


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
            await admin.put(
                "/api/player/emergency",
                headers={"X-CSRF-Token": csrf},
                json={"enabled": True},
            )
            blocked_by_emergency = await admin.post(
                f"/api/playlists/{ready_id}/play",
                headers={"X-CSRF-Token": csrf},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as student:
            student_csrf = await login(student, "student@example.com", "student-password")
            student_play = await student.post(
                f"/api/playlists/{ready_id}/play",
                headers={"X-CSRF-Token": student_csrf},
            )
        return empty_play, no_csrf, student_play, played, blocked_by_emergency

    empty_play, no_csrf, student_play, played, blocked_by_emergency = run(scenario())
    assert empty_play.status_code == 409
    assert no_csrf.status_code == 403
    assert student_play.status_code == 403
    assert played.status_code == 200
    assert played.json()["playback_state"] == "playing"
    assert played.json()["current_track"]["title"] == "Instant Song"
    assert blocked_by_emergency.status_code == 409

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
        track.media_path = audio_file.name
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
                data={"title": "Blocked BGM"},
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            admin_csrf = await login(admin, "admin@example.com", "admin-password")
            no_csrf = await admin.post(
                "/api/media/direct-upload",
                data={"title": "No CSRF BGM"},
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            no_rights = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={"title": "Unconfirmed BGM", "rights_confirmed": "false"},
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            uploaded = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={
                    "title": "Classroom Direct BGM",
                    "artist_or_channel": "AX2 Studio",
                },
                files={"file": ("bgm.mp3", b"direct-bgm-bytes", "audio/mpeg")},
            )
            duplicate = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": admin_csrf},
                data={"title": "Duplicate Direct BGM"},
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
    assert student_admin.status_code == 403
    assert admin_student.status_code == 200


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
        AudioLoudnessNormalizer.parse_measurements(
            '{"input_i":"-inf","input_tp":"-inf","input_lra":"0","input_thresh":"-inf","target_offset":"0"}'
        )
        is None
    )


def test_admin_can_download_approved_track_via_ytdlp_and_recovers_on_error(
    monkeypatch,
) -> None:
    def fake_inspect(path, extension):
        file_path = Path(path)
        file_path.write_bytes(file_path.read_bytes() + b"+replaygain")
        return MediaInspection(duration_seconds=215, gain_db=-4.2)

    monkeypatch.setattr(media_api.manual_upload_provider, "inspect", fake_inspect)

    recorded_calls: list[dict] = []

    def fake_download_source(youtube_url, destination_dir, **kwargs):
        if "9bZkp7q19f0" in youtube_url:
            (Path(destination_dir) / "source.webm.part").write_bytes(b"partial")
            raise MediaProcessingError("network failure")
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(b"ytdlp-raw-source")
        return source_file

    def fake_normalize(input_path, output_path, extension, **kwargs):
        recorded_calls.append(
            {"input_path": Path(input_path), "extension": extension, **kwargs}
        )
        Path(output_path).write_bytes(b"ytdlp-normalized-mp3")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", fake_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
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
    expected_source_hash = hashlib.sha256(b"ytdlp-raw-source").hexdigest()
    expected_final_bytes = b"ytdlp-normalized-mp3+replaygain"
    expected_final_hash = hashlib.sha256(expected_final_bytes).hexdigest()

    assert disabled.status_code == 503
    assert succeeded.status_code == 200
    assert succeeded.json()["status"] == "READY"
    assert succeeded.json()["loudnorm_applied"] is True
    assert succeeded.json()["duration_seconds"] == 215
    assert succeeded.json()["source_sha256"] == expected_source_hash
    assert succeeded.json()["sha256"] == expected_final_hash
    assert failed.status_code == 503
    assert recorded_calls[0]["apply_loudnorm"] is True

    with app.state.testing_session() as session:
        good_track = session.get(Track, UUID(good_approved["track_id"]))
        fail_track = session.get(Track, UUID(fail_approved["track_id"]))
        assert good_track is not None and good_track.media_status == MediaStatus.READY
        assert good_track.source_sha256 == expected_source_hash
        assert good_track.sha256 == expected_final_hash
        assert good_track.media_size_bytes == len(expected_final_bytes)
        saved_file = media_api.get_media_root() / good_track.media_path
        assert saved_file.read_bytes() == expected_final_bytes
        assert [p.name for p in media_api.get_media_root().iterdir()] == [
            good_track.media_path
        ]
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
        assert audit.payload["source_sha256"] == expected_source_hash
        assert audit.payload["sha256"] == expected_final_hash


def test_admin_direct_ytdlp_and_upload_loudnorm(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=140),
    )

    def fake_download_source(youtube_url, destination_dir, **kwargs):
        source_file = Path(destination_dir) / "source.webm"
        source_file.write_bytes(b"direct-ytdlp-raw-bytes")
        return source_file

    def fake_normalize(input_path, output_path, extension, **kwargs):
        if Path(input_path).read_bytes() == b"direct-ytdlp-raw-bytes":
            Path(output_path).write_bytes(b"direct-ytdlp-mp3-bytes")
        else:
            Path(output_path).write_bytes(b"uploaded-then-normalized")

    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", fake_download_source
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
                    "apply_loudnorm": True,
                },
            )
            duplicate_ytdlp = await admin.post(
                "/api/media/direct-ytdlp",
                headers={"X-CSRF-Token": csrf},
                json={
                    "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "title": "Direct YouTube BGM",
                    "apply_loudnorm": True,
                },
            )
            normalized_upload = await admin.post(
                "/api/media/direct-upload",
                headers={"X-CSRF-Token": csrf},
                data={
                    "title": "Normalized Local BGM",
                    "apply_loudnorm": "true",
                },
                files={"file": ("local.mp3", b"raw-local-bytes", "audio/mpeg")},
            )
            return direct_ytdlp, duplicate_ytdlp, normalized_upload

    direct_ytdlp, duplicate_ytdlp, normalized_upload = run(scenario())
    assert direct_ytdlp.status_code == 200
    assert direct_ytdlp.json()["loudnorm_applied"] is True
    assert (
        direct_ytdlp.json()["source_sha256"]
        == hashlib.sha256(b"direct-ytdlp-raw-bytes").hexdigest()
    )
    assert (
        direct_ytdlp.json()["sha256"]
        == hashlib.sha256(b"direct-ytdlp-mp3-bytes").hexdigest()
    )
    assert duplicate_ytdlp.status_code == 409
    assert normalized_upload.status_code == 200
    assert normalized_upload.json()["loudnorm_applied"] is True
    assert (
        normalized_upload.json()["source_sha256"]
        == hashlib.sha256(b"raw-local-bytes").hexdigest()
    )
    assert (
        normalized_upload.json()["sha256"]
        == hashlib.sha256(b"uploaded-then-normalized").hexdigest()
    )
    with app.state.testing_session() as session:
        uploaded_track = session.get(Track, UUID(normalized_upload.json()["track_id"]))
        assert uploaded_track is not None
        assert (
            tmp_path / "media" / uploaded_track.media_path
        ).read_bytes() == b"uploaded-then-normalized"


def test_upload_dual_hash_checks_before_and_after_processing_and_cleans_files(
    monkeypatch,
) -> None:
    def fake_inspect(path, extension):
        file_path = Path(path)
        file_path.write_bytes(file_path.read_bytes() + b"+rg")
        return MediaInspection(duration_seconds=90, gain_db=-3.1)

    normalize_calls = 0

    def fake_normalize(input_path, output_path, extension, **kwargs):
        nonlocal normalize_calls
        normalize_calls += 1
        Path(output_path).write_bytes(b"shared-normalized-audio")

    monkeypatch.setattr(media_api.manual_upload_provider, "inspect", fake_inspect)
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": csrf}

            first = await admin.post(
                "/api/media/direct-upload",
                headers=headers,
                data={"title": "Original Track", "apply_loudnorm": "true"},
                files={"file": ("first.mp3", b"raw-upload-A", "audio/mpeg")},
            )
            calls_after_first = normalize_calls

            # 1차 중복 검사: 동일 원본 업로드 시 normalize를 실행하지 않고 차단
            dup_before_work = await admin.post(
                "/api/media/direct-upload",
                headers=headers,
                data={"title": "Duplicate Raw", "apply_loudnorm": "true"},
                files={"file": ("first-copy.mp3", b"raw-upload-A", "audio/mpeg")},
            )
            calls_after_dup_before = normalize_calls

            # 교차 중복 검사: 이미 저장된 최종 파일을 다시 업로드할 때도 1차에서 차단
            dup_reupload_final = await admin.post(
                "/api/media/direct-upload",
                headers=headers,
                data={"title": "Reuploaded Final", "apply_loudnorm": "false"},
                files={
                    "file": (
                        "saved-copy.mp3",
                        b"shared-normalized-audio+rg",
                        "audio/mpeg",
                    )
                },
            )

            # 2차 중복 검사: 다른 원본이지만 처리 후 최종 저장 파일이 동일하면 차단
            dup_after_work = await admin.post(
                "/api/media/direct-upload",
                headers=headers,
                data={"title": "Same Output Track", "apply_loudnorm": "true"},
                files={"file": ("second.mp3", b"raw-upload-B", "audio/mpeg")},
            )
            calls_after_dup_after = normalize_calls

            return (
                first,
                dup_before_work,
                dup_reupload_final,
                dup_after_work,
                calls_after_first,
                calls_after_dup_before,
                calls_after_dup_after,
            )

    (
        first,
        dup_before_work,
        dup_reupload_final,
        dup_after_work,
        calls_after_first,
        calls_after_dup_before,
        calls_after_dup_after,
    ) = run(scenario())

    assert first.status_code == 200
    assert first.json()["source_sha256"] == hashlib.sha256(b"raw-upload-A").hexdigest()
    assert (
        first.json()["sha256"]
        == hashlib.sha256(b"shared-normalized-audio+rg").hexdigest()
    )
    assert dup_before_work.status_code == 409
    assert calls_after_first == 1
    assert calls_after_dup_before == 1
    assert dup_reupload_final.status_code == 409
    assert dup_after_work.status_code == 409
    assert calls_after_dup_after == 2

    with app.state.testing_session() as session:
        tracks = session.scalars(select(Track)).all()
        assert len(tracks) == 1
        assert [p.name for p in media_api.get_media_root().iterdir()] == [
            tracks[0].media_path
        ]


def test_ytdlp_dual_hash_checks_before_and_after_normalize_and_cleans_files(
    monkeypatch,
) -> None:
    def fake_inspect(path, extension):
        file_path = Path(path)
        file_path.write_bytes(file_path.read_bytes() + b"+rg")
        return MediaInspection(duration_seconds=180, gain_db=-2.5)

    def fake_download_source(youtube_url, destination_dir, **kwargs):
        source_file = Path(destination_dir) / "source.webm"
        if "3JZ_D3ELwOQ" in youtube_url:
            source_file.write_bytes(b"yt-raw-different")
        else:
            source_file.write_bytes(b"yt-raw-shared")
        return source_file

    normalize_calls = 0

    def fake_normalize(input_path, output_path, extension, **kwargs):
        nonlocal normalize_calls
        normalize_calls += 1
        Path(output_path).write_bytes(b"yt-final-shared")

    monkeypatch.setattr(media_api.manual_upload_provider, "inspect", fake_inspect)
    monkeypatch.setattr(
        media_api.ytdlp_acquisition_provider, "download_source", fake_download_source
    )
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer, "normalize", fake_normalize
    )

    async def scenario():
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as admin:
            csrf = await login(admin, "admin@example.com", "admin-password")
            headers = {"X-CSRF-Token": csrf}

            first = await admin.post(
                "/api/media/direct-ytdlp",
                headers=headers,
                json={
                    "youtube_url": "https://youtu.be/dQw4w9WgXcQ",
                    "title": "YT First",
                    "apply_loudnorm": True,
                },
            )
            calls_after_first = normalize_calls

            # 1차 중복 검사: 다른 YouTube ID지만 원본 파일이 동일 -> normalize 전 차단
            dup_before_normalize = await admin.post(
                "/api/media/direct-ytdlp",
                headers=headers,
                json={
                    "youtube_url": "https://youtu.be/9bZkp7q19f0",
                    "title": "YT Same Raw",
                    "apply_loudnorm": True,
                },
            )
            calls_after_dup_before = normalize_calls

            # 2차 중복 검사: 원본은 다르지만 변환·태깅 후 최종 저장 파일이 동일 -> 저장 전 차단
            dup_after_normalize = await admin.post(
                "/api/media/direct-ytdlp",
                headers=headers,
                json={
                    "youtube_url": "https://youtu.be/3JZ_D3ELwOQ",
                    "title": "YT Same Final",
                    "apply_loudnorm": True,
                },
            )
            calls_after_dup_after = normalize_calls

            return (
                first,
                dup_before_normalize,
                dup_after_normalize,
                calls_after_first,
                calls_after_dup_before,
                calls_after_dup_after,
            )

    (
        first,
        dup_before_normalize,
        dup_after_normalize,
        calls_after_first,
        calls_after_dup_before,
        calls_after_dup_after,
    ) = run(scenario())

    assert first.status_code == 200
    assert (
        first.json()["source_sha256"] == hashlib.sha256(b"yt-raw-shared").hexdigest()
    )
    assert first.json()["sha256"] == hashlib.sha256(b"yt-final-shared+rg").hexdigest()
    assert dup_before_normalize.status_code == 409
    assert calls_after_first == 1
    assert calls_after_dup_before == 1
    assert dup_after_normalize.status_code == 409
    assert calls_after_dup_after == 2

    with app.state.testing_session() as session:
        tracks = session.scalars(select(Track)).all()
        assert len(tracks) == 1
        assert tracks[0].youtube_video_id == "dQw4w9WgXcQ"
        assert [p.name for p in media_api.get_media_root().iterdir()] == [
            tracks[0].media_path
        ]


def test_cleanup_stale_temp_files_removes_only_hidden_temp_artifacts(tmp_path) -> None:
    real_track = tmp_path / "df4e94a8-cc11-4f45-a229-1298e62d9967.mp3"
    real_track.write_bytes(b"audio")

    upload_dir = tmp_path / ".upload-stale"
    upload_dir.mkdir()
    (upload_dir / "source.mp3").write_bytes(b"tmp")

    ytdlp_dir = tmp_path / ".ytdlp-stale"
    ytdlp_dir.mkdir()
    (ytdlp_dir / "source.webm.part").write_bytes(b"partial")

    (tmp_path / ".norm-stale.mp3").write_bytes(b"norm")
    (tmp_path / ".ytdlp-out-stale.mp3").write_bytes(b"out")

    removed = cleanup_stale_temp_files(tmp_path)
    assert removed == 4
    assert [p.name for p in tmp_path.iterdir()] == [real_track.name]
