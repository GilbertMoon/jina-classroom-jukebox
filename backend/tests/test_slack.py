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
from backend.app.models import SongRequest, User
from backend.app.models.entities import RequestStatus, UserRole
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

    async def record_followup(db, track_id, user):
        followups.append((track_id, user.id))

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
            action = message["blocks"][1]["elements"][0]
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
            assert (await click("U_OTHER")).status_code == 403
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
            assert [method for method, _ in messages] == ["chat.postMessage", "chat.update", "chat.update"]
            assert messages[1] == messages[2]
            assert followups == [(track_id, admin_id)]

    asyncio.run(exercise())
