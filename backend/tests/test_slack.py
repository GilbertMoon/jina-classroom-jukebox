import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.app.api import slack as slack_api, song_requests
from backend.app.main import app
from backend.app.models import SongRequest, Track, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.services import slack
from backend.tests.test_main import create_student_request, isolated_database, login  # noqa: F401


def test_slack_song_approval(monkeypatch, isolated_database):
    sessions = app.state.testing_session
    with sessions() as db:
        admin_id = db.scalar(select(User.id).where(User.role == UserRole.ADMIN))

    for key, value in {
        "SLACK_BOT_TOKEN": "test-token",
        "SLACK_SIGNING_SECRET": "test-signing-secret",
        "SLACK_CHANNEL_ID": "C_TEST",
        "SLACK_TEAM_ID": "T_TEST",
        "SLACK_APPROVER_USER_ID": "U_ADMIN",
        "SLACK_APPROVER_ADMIN_ID": str(admin_id),
    }.items():
        monkeypatch.setenv(key, value)

    messages = []
    followups = []
    warnings = []

    def capture_warning(template, *args):
        warnings.append(template % args)

    monkeypatch.setattr(slack_api.logger, "warning", capture_warning)

    async def record_followup(db, track_id, user):
        followups.append((track_id, user.id))
        assert "음원 다운로드 중" in messages[-1][1]["text"]
        db.get(Track, track_id).media_status = MediaStatus.READY
        db.commit()

    monkeypatch.setattr(song_requests, "is_ytdlp_enabled", lambda: True)
    monkeypatch.setattr(song_requests, "download_after_approval", record_followup)

    def capture(method, message):
        messages.append((method, message))

    monkeypatch.setattr(slack, "send_slack_message", capture)
    monkeypatch.setattr(slack_api, "send_slack_message", capture)
    monkeypatch.setattr(slack_api, "SessionLocal", sessions)

    async def exercise():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            token = await login(client, "student@example.com", "student-password")
            song = await create_student_request(client, token)
            method, message = messages[0]
            assert method == "chat.postMessage"
            assert message["channel"] == "C_TEST"
            assert "student@example.com" not in json.dumps(message)
            assert message["blocks"][0]["text"]["text"].endswith("\n신청한 사람: Student")
            action = message["blocks"][1]["elements"][0]
            assert action["text"]["text"] == "승인 및 다운로드"
            payload = {
                "type": "block_actions",
                "actions": [action],
                "team": {"id": "T_TEST"},
                "channel": {"id": "C_TEST"},
                "user": {"id": "U_ADMIN"},
                "message": {"ts": "1700000000.000001"},
            }

            async def click(user, valid_signature=True):
                payload["user"]["id"] = user
                body = urlencode({"payload": json.dumps(payload)})
                timestamp = str(int(time.time()))
                signature = hmac.new(
                    b"test-signing-secret", f"v0:{timestamp}:{body}".encode(), hashlib.sha256,
                ).hexdigest()
                return await client.post("/api/slack/actions", content=body, headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Slack-Request-Timestamp": timestamp,
                    "X-Slack-Signature": f"v0={signature}" if valid_signature else "v0=invalid",
                })

            assert (await click("U_ADMIN", valid_signature=False)).status_code == 401
            assert not warnings
            assert (await click("U_OTHER")).status_code == 403
            assert warnings == ["Slack approval rejected: mismatch=approver"]
            payload["team"] = None
            payload["channel"] = {"id": "C_OTHER"}
            assert (await click("U_ADMIN")).status_code == 403
            assert warnings[-1] == "Slack approval rejected: mismatch=team,channel"
            payload["team"] = {"id": "T_TEST"}
            payload["channel"] = {"id": "C_TEST"}
            with sessions() as db:
                assert db.get(SongRequest, UUID(song["id"])).status == RequestStatus.PENDING

            assert (await click("U_ADMIN")).status_code == 200
            with sessions() as db:
                request = db.get(SongRequest, UUID(song["id"]))
                assert request.status == RequestStatus.APPROVED
                assert request.reviewed_by == admin_id
                reviewed_at = request.reviewed_at
                track_id = request.track_id

            assert (await click("U_ADMIN")).status_code == 200
            with sessions() as db:
                assert db.get(SongRequest, UUID(song["id"])).reviewed_at == reviewed_at
            assert [method for method, _ in messages] == ["chat.postMessage", "chat.update", "chat.update", "chat.update"]
            assert "승인 완료 · 음원 다운로드 중" in messages[1][1]["text"]
            assert "음원 준비 완료" in messages[2][1]["text"]
            assert all("신청한 사람: Student\n" in message["text"] for _, message in messages[1:])
            assert messages[2] == messages[3]
            assert followups == [(track_id, admin_id)]

    asyncio.run(exercise())


def test_slack_approval_only_and_failed_status(monkeypatch):
    messages = []
    for key in ("SIGNING_SECRET", "CHANNEL_ID", "TEAM_ID", "APPROVER_USER_ID", "APPROVER_ADMIN_ID"):
        monkeypatch.setenv("SLACK_" + key, "configured")
    monkeypatch.setattr(slack, "send_slack_message", lambda method, message: messages.append(message))
    slack.notify_song_request("sample", "테스트", "김민지", needs_download=False)
    assert messages[0]["blocks"][1]["elements"][0]["text"]["text"] == "승인"
    track = Track(title="테스트", media_status=MediaStatus.PENDING_ACQUISITION)
    song = SongRequest(track=track, requester=User(name="김민지"))
    assert "등록 대기" in slack_api.approval_result(song)
    track.media_error = "internal details"
    result = slack_api.approval_result(song)
    assert "다운로드 실패" in result and "internal details" not in result
