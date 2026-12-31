"""음원 등록 대기에 남은 곡을 Slack 에서 다시 받기."""

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from backend.app.api import slack as slack_api
from backend.app.main import app
from backend.app.models import User
from backend.app.models.entities import UserRole
from backend.app.services import slack
from backend.app.services.media import MediaProcessingError
from backend.tests.test_download_on_approval import (
    VIDEO,
    download_on_approval,  # noqa: F401
    fail_download,
    listed_request,
)
from backend.tests.test_main import approve_request, isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    as_admin,
    as_student,
    fake_audio,  # noqa: F401
    no_votes,  # noqa: F401
    request_song,
    saved_titles,
    session,
)

REASON = "비공개 영상이라 받을 수 없어요."


@pytest.fixture
def messages(monkeypatch) -> list[dict]:
    with session() as db:
        admin_id = db.scalar(select(User.id).where(User.role == UserRole.ADMIN))
    for key, value in {
        "SIGNING_SECRET": "test-signing-secret",
        "CHANNEL_ID": "C_TEST",
        "TEAM_ID": "T_TEST",
        "APPROVER_USER_ID": "U_ADMIN",
        "APPROVER_ADMIN_ID": str(admin_id),
    }.items():
        monkeypatch.setenv(f"SLACK_{key}", value)
    sent: list[dict] = []
    for module in (slack, slack_api):
        monkeypatch.setattr(module, "send_slack_message", lambda method, message: sent.append(message))
    monkeypatch.setattr(slack_api, "SessionLocal", app.state.testing_session)
    return sent


def button(message: dict) -> dict | None:
    actions = [block for block in message["blocks"] if block["type"] == "actions"]
    return actions[0]["elements"][0] if actions else None


async def click(action: dict, user: str = "U_ADMIN") -> int:
    body = urlencode({"payload": json.dumps({
        "type": "block_actions",
        "actions": [action],
        "team": {"id": "T_TEST"},
        "channel": {"id": "C_TEST"},
        "user": {"id": user},
        "message": {"ts": "1700000000.000001"},
    })})
    timestamp = str(int(time.time()))
    signature = hmac.new(
        b"test-signing-secret", f"v0:{timestamp}:{body}".encode(), hashlib.sha256,
    ).hexdigest()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/slack/actions", content=body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": f"v0={signature}",
        })
    return response.status_code


def test_failed_download_is_retried_from_the_same_message(monkeypatch, messages) -> None:
    songs = add_playlist(["A"])

    async def scenario():
        async with as_student() as student:
            await request_song(student, VIDEO, "New")
        with monkeypatch.context() as patch:
            fail_download(patch, MediaProcessingError(REASON))
            assert await click(button(messages[0])) == 200
            failed = messages[-1]
            assert await click(button(failed)) == 200
            failed_again = messages[-1]
        waiting = await listed_request()
        assert await click(button(failed), user="U_OTHER") == 403
        assert (await listed_request())["media_status"] == waiting["media_status"]
        before = len(messages)
        assert await click(button(failed_again)) == 200
        return failed, failed_again, waiting, messages[before:], await listed_request()

    failed, failed_again, waiting, retried, finished = asyncio.run(scenario())
    assert (waiting["status"], waiting["media_status"]) == ("APPROVED", "PENDING_ACQUISITION")
    assert "음원 다운로드 실패" in failed["text"] and REASON not in failed["text"]
    assert button(failed)["text"]["text"] == "음원 다시 받기"
    assert button(failed_again) == button(failed)
    assert ["음원 다운로드 중" in retried[0]["text"], "음원 준비 완료" in retried[1]["text"]] == [True, True]
    # 받는 중이거나 다 받은 곡에는 누를 버튼이 없음
    assert [button(message) for message in retried] == [None, None]
    assert finished["media_status"] == "READY"
    assert saved_titles(songs["playlist"]) == ["A", "New"]


def test_song_approved_on_the_website_is_fetched_from_its_slack_message(monkeypatch, messages) -> None:
    add_playlist(["A"])

    async def scenario():
        async with as_student() as student:
            song = await request_song(student, VIDEO, "New")
        with monkeypatch.context() as patch:
            fail_download(patch, MediaProcessingError(REASON))
            async with as_admin() as admin:
                await approve_request(admin, admin.headers["X-CSRF-Token"], song)
        waiting = await listed_request()
        assert await click(button(messages[0])) == 200
        return waiting, await listed_request()

    waiting, finished = asyncio.run(scenario())
    assert waiting["media_status"] == "PENDING_ACQUISITION"
    assert finished["media_status"] == "READY"
    assert "음원 준비 완료" in messages[-1]["text"]


def test_no_retry_button_without_automatic_download(monkeypatch, messages) -> None:
    monkeypatch.setenv("YTDLP_ENABLED", "false")

    async def scenario():
        async with as_student() as student:
            await request_song(student, VIDEO, "New")
        assert await click(button(messages[0])) == 200

    asyncio.run(scenario())
    assert "음원 등록 대기 중" in messages[-1]["text"]
    assert button(messages[-1]) is None


def test_removed_song_is_not_fetched(monkeypatch, messages) -> None:
    async def scenario():
        async with as_student() as student:
            await request_song(student, VIDEO, "New")
            with monkeypatch.context() as patch:
                fail_download(patch, MediaProcessingError(REASON))
                assert await click(button(messages[0])) == 200
            mine = (await student.get("/api/requests/me")).json()[0]
            assert (await student.post(f"/api/requests/{mine['id']}/withdraw")).status_code == 200
        assert await click(button(messages[-1])) == 200

    asyncio.run(scenario())
    assert "더 이상 승인 대기 중인 신청곡이 아니에요" in messages[-1]["text"]
    assert button(messages[-1]) is None
