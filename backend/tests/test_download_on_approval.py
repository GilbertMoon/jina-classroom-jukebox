"""승인하면 음원까지 바로 받기 · 받지 못한 곡은 이유와 함께 음원 등록 대기에 남기기."""

import asyncio
from pathlib import Path
import subprocess
from uuid import UUID

import pytest
from sqlalchemy import delete, select

from backend.app.api import media as media_api
from backend.app.api import song_requests as song_requests_api
from backend.app.config import is_ytdlp_enabled
from backend.app.models import ControlAuditLog, SongRequest, Track, User
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services import media as media_service
from backend.app.services.media import (
    MediaProcessingError,
    YtDlpAcquisitionProvider,
    explain_ytdlp_failure,
)
from backend.tests.test_main import approve_request, isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    as_admin,
    as_student,
    fake_audio,  # noqa: F401
    no_votes,  # noqa: F401
    queue_titles,
    request_song,
    saved_titles,
    session,
)


VIDEO = "dQw4w9WgXcQ"


@pytest.fixture(autouse=True)
def download_on_approval(approve_without_downloading, fake_audio, monkeypatch):  # noqa: F811
    monkeypatch.setattr(song_requests_api, "is_ytdlp_enabled", is_ytdlp_enabled)


async def request_and_approve(title: str = "New") -> dict:
    """시험용 클라이언트는 뒤에서 하는 일까지 끝난 뒤에 응답을 돌려줌."""
    async with as_student() as student:
        song = await request_song(student, VIDEO, title)
    async with as_admin() as admin:
        return await approve_request(admin, admin.headers["X-CSRF-Token"], song)


async def listed_request() -> dict:
    async with as_admin() as admin:
        return (await admin.get("/api/requests")).json()[0]


def fail_download(monkeypatch, error: Exception) -> None:
    def download(youtube_url, destination_dir, **kwargs):
        raise error

    monkeypatch.setattr(media_api.ytdlp_acquisition_provider, "download_source", download)


def test_approving_downloads_the_song_and_places_it(monkeypatch) -> None:
    songs = add_playlist(["A", "B"])
    loudnorm: list[bool] = []

    def normalize(source, output, extension, *, apply_loudnorm, **kwargs):
        loudnorm.append(apply_loudnorm)
        Path(output).write_bytes(Path(source).read_bytes() + b"-mp3")

    monkeypatch.setattr(media_api.audio_loudness_normalizer, "normalize", normalize)

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
        return await request_and_approve(), await listed_request()

    approved, finished = asyncio.run(scenario())
    assert (approved["status"], approved["media_status"]) == ("APPROVED", "PROCESSING")
    assert (finished["media_status"], finished["media_error"]) == ("READY", None)
    assert loudnorm == [True]
    assert saved_titles(songs["playlist"]) == ["A", "B", "New"]
    assert queue_titles()[:2] == ["A", "New"]
    with session() as db:
        actions = set(db.scalars(select(ControlAuditLog.action)))
    assert {"request.approve", "media.ytdlp_download", "playlist.items.auto_add"} <= actions


def test_failed_download_waits_with_a_reason_and_can_be_retried(monkeypatch) -> None:
    songs = add_playlist(["A"])
    reason = "비공개 영상이라 받을 수 없어요."

    async def scenario():
        with monkeypatch.context() as patch:
            fail_download(patch, MediaProcessingError(reason))
            approved = await request_and_approve()
            failed = await listed_request()
        async with as_student() as student:
            mine = (await student.get("/api/requests/me")).json()[0]
        async with as_admin() as admin:
            retried = await admin.post(
                "/api/media/ytdlp", json={"track_id": approved["track_id"]}
            )
        return failed, mine, retried, await listed_request()

    failed, mine, retried, finished = asyncio.run(scenario())
    assert (failed["status"], failed["media_status"]) == ("APPROVED", "PENDING_ACQUISITION")
    assert failed["media_error"] == reason
    # 이유는 관리자에게만 보임
    assert "media_error" not in mine
    assert (retried.status_code, retried.json()["playlist_name"]) == (200, "Class Mix")
    assert (finished["media_status"], finished["media_error"]) == ("READY", None)
    assert saved_titles(songs["playlist"]) == ["A", "New"]


def test_unexpected_error_also_leaves_the_song_waiting(monkeypatch) -> None:
    fail_download(monkeypatch, RuntimeError("disk full"))

    async def scenario():
        await request_and_approve()
        return await listed_request()

    waiting = asyncio.run(scenario())
    assert waiting["media_status"] == "PENDING_ACQUISITION"
    assert waiting["media_error"] == media_api.UNKNOWN_DOWNLOAD_ERROR


def test_approval_without_ytdlp_waits_for_audio_as_before(monkeypatch) -> None:
    monkeypatch.setenv("YTDLP_ENABLED", "false")
    fail_download(monkeypatch, AssertionError("must not download"))

    async def scenario():
        return await request_and_approve(), await listed_request()

    approved, waiting = asyncio.run(scenario())
    assert approved["media_status"] == waiting["media_status"] == "PENDING_ACQUISITION"
    assert waiting["media_error"] is None


def test_song_withdrawn_during_a_failed_download_does_not_wait(monkeypatch) -> None:
    def download(youtube_url, destination_dir, **kwargs):
        with session() as db:
            db.execute(delete(SongRequest))
            db.commit()
        raise MediaProcessingError("network failure")

    monkeypatch.setattr(media_api.ytdlp_acquisition_provider, "download_source", download)
    approved = asyncio.run(request_and_approve())
    with session() as db:
        track = db.get(Track, UUID(approved["track_id"]))
        assert (track.media_status, track.media_error) == (MediaStatus.NOT_AVAILABLE, None)


def test_song_requested_during_a_failed_direct_download_is_kept(monkeypatch) -> None:
    def download(youtube_url, destination_dir, **kwargs):
        with session() as db:
            student = db.scalar(select(User).where(User.email == "student@example.com"))
            track = db.scalar(select(Track).where(Track.youtube_video_id == VIDEO))
            db.add(
                SongRequest(
                    user_id=student.id, track_id=track.id, status=RequestStatus.APPROVED
                )
            )
            db.commit()
        raise MediaProcessingError("network failure")

    monkeypatch.setattr(media_api.ytdlp_acquisition_provider, "download_source", download)

    async def scenario():
        async with as_admin() as admin:
            failed = await admin.post(
                "/api/media/direct-ytdlp",
                json={"youtube_url": f"https://youtu.be/{VIDEO}", "title": "Direct"},
            )
        return failed, await listed_request()

    failed, waiting = asyncio.run(scenario())
    assert failed.status_code == 503
    assert (waiting["title"], waiting["media_status"]) == ("Direct", "PENDING_ACQUISITION")


def test_ytdlp_errors_are_explained_in_korean(monkeypatch, tmp_path) -> None:
    stderr = f"ERROR: [youtube] {VIDEO}: Video unavailable. This video is private\n"
    monkeypatch.setattr(
        media_service.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "", stderr),
    )
    with pytest.raises(MediaProcessingError, match="비공개 영상"):
        YtDlpAcquisitionProvider(media_service.audio_loudness_normalizer).download_source(
            f"https://youtu.be/{VIDEO}", tmp_path
        )
    assert "잠시 막았어요" in explain_ytdlp_failure("Sign in to confirm you’re not a bot")
    assert "나이 확인" in explain_ytdlp_failure("Sign in to confirm your age.")
    assert "연결하지 못했어요" in explain_ytdlp_failure("[Errno -3] Temporary failure in name resolution")
    # 모르는 오류는 원래 내용을 함께 보여 줌
    assert explain_ytdlp_failure("Something new").endswith("Something new")
