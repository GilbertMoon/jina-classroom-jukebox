"""자정 정리: 좋아요 많은 10곡만 남기기."""

import asyncio
from datetime import datetime, time, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    ControlAuditLog,
    Playlist,
    PlaylistItem,
    Schedule,
    SongRequest,
    SystemSetting,
    Track,
    TrackLike,
    User,
)
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.nightly_cleanup import KEY, clean_up_if_due
from backend.app.services.player import PlayerConnectionError, player
from backend.app.services.request_line import load_queue, player_track
from backend.app.services.scheduler import schedule_runner
from backend.tests.test_main import isolated_database  # noqa: F401  (autouse fixture)
from backend.tests.test_song_queue import (
    add_playlist,
    add_request,
    as_admin,
    as_student,
    line_up_request,
    queue_titles,
    saved_titles,
    session,
)


# 서울 시각으로 12월 24일 23:59와 25일 00:00
BEFORE_MIDNIGHT = datetime(2026, 12, 24, 14, 59, tzinfo=timezone.utc)
MIDNIGHT = datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc)
TITLES = [f"Song {number:02}" for number in range(1, 14)]


def add_likes(likes: dict[UUID, int]) -> None:
    with session() as db:
        fans = [
            User(name=f"Fan {number}", email=f"fan{number}@example.com")
            for number in range(max(likes.values()))
        ]
        db.add_all(fans)
        db.flush()
        for track_id, count in likes.items():
            db.add_all(TrackLike(user_id=fan.id, track_id=track_id) for fan in fans[:count])
        db.commit()


def add_class_list() -> dict:
    """Song 13 has the most likes and Song 01 has the fewest."""
    songs = add_playlist(TITLES)
    add_likes({songs[title]: number for number, title in enumerate(TITLES, start=1)})
    return songs


def play(titles: list[str], songs: dict) -> None:
    with session() as db:
        tracks = [player_track(db.get(Track, songs[title])) for title in titles]
        loaded = load_queue(db, tracks, "Class Mix")
        player.play(loaded.position)


def clean_up(now: datetime = MIDNIGHT) -> None:
    with session() as db:
        if db.get(SystemSetting, KEY) is None:
            clean_up_if_due(db, BEFORE_MIDNIGHT)
        clean_up_if_due(db, now)


def state_of(track_id: UUID) -> MediaStatus:
    with session() as db:
        return db.get(Track, track_id).media_status


def test_only_the_ten_most_liked_songs_stay_after_midnight() -> None:
    songs = add_class_list()
    play(TITLES, songs)

    with session() as db:
        clean_up_if_due(db, BEFORE_MIDNIGHT)
        clean_up_if_due(db, BEFORE_MIDNIGHT + timedelta(seconds=59))
    assert saved_titles(songs["playlist"]) == TITLES

    clean_up()
    assert saved_titles(songs["playlist"]) == TITLES[3:]
    assert queue_titles() == TITLES[3:]
    assert player.status()["playback_state"] == "playing"
    assert player.status()["current_track"]["title"] == "Song 04"
    assert state_of(songs["Song 01"]) == MediaStatus.BLOCKED
    assert state_of(songs["Song 13"]) == MediaStatus.READY
    with session() as db:
        logs = db.scalars(select(ControlAuditLog)).all()
        assert [log.action for log in logs] == ["player.nightly_cleanup"]
        assert len(logs[0].payload["removed"]) == 3


def test_cleanup_runs_once_a_day_and_again_the_next_day() -> None:
    songs = add_class_list()
    clean_up()
    with session() as db:
        playlist = db.get(Playlist, songs["playlist"])
        track_id = uuid4()
        playlist.items.append(
            PlaylistItem(
                track=Track(
                    id=track_id,
                    title="Added in class",
                    media_status=MediaStatus.READY,
                    media_path=f"{track_id}.mp3",
                ),
                position=50,
            )
        )
        db.commit()

    clean_up(MIDNIGHT + timedelta(hours=23, minutes=59))
    assert saved_titles(songs["playlist"]) == [*TITLES[3:], "Added in class"]

    # 자정에 서버가 꺼져 있었어도, 켜진 뒤에 정리함
    clean_up(MIDNIGHT + timedelta(hours=33))
    assert saved_titles(songs["playlist"]) == TITLES[3:]


def test_newer_request_wins_a_tie_like_in_the_chart() -> None:
    songs = add_playlist(TITLES[:11])
    for hours, title in enumerate(TITLES[:11]):
        add_request(songs[title], BEFORE_MIDNIGHT - timedelta(hours=hours))
    clean_up()
    assert saved_titles(songs["playlist"]) == TITLES[:10]


def test_requests_that_have_not_been_played_stay() -> None:
    songs = add_class_list()
    play(TITLES[3:], songs)
    line_up_request(songs["Song 01"], join=True)
    clean_up()
    assert saved_titles(songs["playlist"]) == ["Song 01", *TITLES[3:]]
    assert player.status()["next_track"]["title"] == "Song 01"

    # 한 번 나온 다음 자정에는 다른 노래와 똑같이 순위를 따짐
    player.next()
    player.next()
    clean_up(MIDNIGHT + timedelta(days=1))
    assert saved_titles(songs["playlist"]) == TITLES[3:]


def test_songs_in_a_separate_playlist_are_left_alone() -> None:
    songs = add_class_list()
    winter = add_playlist(["Winter Song"], name="Winter", is_active=False)
    add_request(songs["Song 02"])
    with session() as db:
        db.add(PlaylistItem(playlist_id=winter["playlist"], track_id=songs["Song 01"], position=2))
        db.commit()
    play([*TITLES, "Winter Song"], {**songs, **winter})

    clean_up()
    assert saved_titles(songs["playlist"]) == TITLES[3:]
    assert saved_titles(winter["playlist"]) == ["Winter Song", "Song 01"]
    assert state_of(songs["Song 01"]) == MediaStatus.READY
    assert "Winter Song" in queue_titles()
    assert "Song 01" not in queue_titles()


def test_queue_without_a_playlist_is_cleaned_too() -> None:
    songs = add_class_list()
    with session() as db:
        for item in db.scalars(select(PlaylistItem)):
            db.delete(item)
        db.delete(db.get(Playlist, songs["playlist"]))
        db.commit()
    play(TITLES, songs)
    clean_up()
    assert queue_titles() == TITLES[3:]


def test_student_sees_why_a_song_left_and_can_request_it_again() -> None:
    songs = add_class_list()
    video_id = "nightlySong"
    with session() as db:
        track = db.get(Track, songs["Song 01"])
        track.youtube_video_id = video_id
        track.source_url = f"https://www.youtube.com/watch?v={video_id}"
        db.commit()
    add_request(songs["Song 01"])
    with session() as db:
        # 같은 노래를 다른 사람이 새로 신청해 둔 것은 승인 대기로 남음
        other = db.scalar(select(User).where(User.email == "fan1@example.com"))
        db.add(SongRequest(user_id=other.id, track_id=songs["Song 01"]))
        db.commit()
    clean_up()

    async def scenario():
        async with as_student() as student:
            mine = (await student.get("/api/requests/me")).json()[0]
            assert mine["status"] == "REJECTED"
            assert mine["taken_off"] is True
            assert "자정 정리" in mine["reject_reason"]
            chart = (await student.get("/api/requests/community")).json()
            assert [(item["title"], item["status"]) for item in chart] == [("Song 01", "PENDING")]
            again = await student.post(
                "/api/requests",
                json={"youtube_url": mine["youtube_url"], "title": mine["title"]},
            )
            assert again.status_code == 201
            assert again.json()["taken_off"] is False
        async with as_admin() as admin:
            approved = await admin.post(
                f"/api/requests/{again.json()['id']}/review", json={"decision": "APPROVE"}
            )
            assert approved.json()["media_status"] == "READY"
            assert approved.json()["playlist_name"] == "Class Mix"

    asyncio.run(scenario())
    assert saved_titles(songs["playlist"]) == [*TITLES[3:], "Song 01"]


def test_offline_player_delays_the_cleanup(monkeypatch) -> None:
    songs = add_class_list()

    def offline():
        raise PlayerConnectionError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(player, "queue", offline)
        clean_up()
        assert saved_titles(songs["playlist"]) == TITLES
    clean_up(MIDNIGHT + timedelta(minutes=1))
    assert saved_titles(songs["playlist"]) == TITLES[3:]


def test_cleanup_does_not_restart_the_schedule() -> None:
    songs = add_class_list()
    with session() as db:
        db.add(
            Schedule(
                name="All day",
                weekdays=list(range(7)),
                start_time=time(0, 0),
                end_time=time(23, 59),
                playlist_id=songs["playlist"],
            )
        )
        db.commit()
        schedule_runner.evaluate(MIDNIGHT, db)
    player.play(6)
    clean_up()
    with session() as db:
        schedule_runner.evaluate(MIDNIGHT + timedelta(seconds=1), db)
        assert db.scalar(select(func.count()).select_from(Playlist)) == 1
    assert player.status()["current_track"]["title"] == "Song 07"
    schedule_runner.reset()


@pytest.mark.parametrize("count", [0, 3, 10])
def test_short_lists_are_not_touched(count: int) -> None:
    songs = add_playlist(TITLES[:count])
    clean_up()
    assert saved_titles(songs["playlist"]) == TITLES[:count]
    with session() as db:
        assert db.scalars(select(ControlAuditLog)).all() == []


def test_admin_reinstates_removed_requests_without_interrupting_playback() -> None:
    songs = add_class_list()
    track_id = songs["Song 01"]
    add_request(track_id)
    add_request(track_id, email="another@example.com")
    play(TITLES[3:], songs)
    clean_up()
    before = player.status()["current_track"]
    url = f"/api/media/{track_id}/reinstate"

    async def scenario():
        async with as_student() as student:
            assert (await student.post(url)).status_code == 403
            async with as_admin() as admin:
                assert (await admin.get("/api/requests")).json()[0]["taken_off"]
                assert (await admin.post(url, headers={"X-CSRF-Token": "invalid"})).status_code == 403
                result = await admin.post(url)
                assert result.status_code == 200
                assert result.json() == {
                    "restored_requests": 2, "media_status": "READY",
                    "playlist_name": "Class Mix", "in_request_line": True,
                }
                assert (await admin.post(url)).status_code == 409
                assert (await admin.post(f"/api/media/{uuid4()}/reinstate")).status_code == 404
                assert not (await admin.get("/api/requests")).json()[0]["taken_off"]
            mine = (await student.get("/api/requests/me")).json()[0]
            assert mine["status"] == "APPROVED" and mine["reject_reason"] is None
            assert not mine["taken_off"]

    asyncio.run(scenario())
    assert saved_titles(songs["playlist"]) == [*TITLES[3:], "Song 01"]
    assert player.status()["current_track"]["id"] == before["id"]
    assert queue_titles().count("Song 01") == 1
    with session() as db:
        log = db.scalars(select(ControlAuditLog).where(
            ControlAuditLog.action == "player.song_reinstated"
        )).one()
        assert log.admin_id and len(log.payload["request_ids"]) == 2


def test_reinstate_preserves_pending_and_manual_rejections() -> None:
    songs = add_class_list()
    track_id = songs["Song 01"]
    add_request(track_id)
    clean_up()
    add_request(track_id, status=RequestStatus.PENDING, email="another@example.com")
    url = f"/api/media/{track_id}/reinstate"

    async def scenario():
        async with as_admin() as admin:
            assert (await admin.post(url)).status_code == 409
            pending = (await admin.get("/api/requests")).json()[0]
            assert pending["status"] == "PENDING"
            reject = await admin.post(
                f"/api/requests/{pending['id']}/review",
                json={"decision": "REJECT", "reject_reason": "Keep this rejection"},
            )
            assert reject.status_code == 200
            assert (await admin.get("/api/requests")).json()[0]["taken_off"]
            assert (await admin.post(url)).json()["restored_requests"] == 1
            assert (await admin.get("/api/requests")).json()[0]["status"] == "APPROVED"

    asyncio.run(scenario())
    with session() as db:
        rejected = db.scalars(select(SongRequest).where(
            SongRequest.status == RequestStatus.REJECTED
        )).one()
        assert rejected.reject_reason == "Keep this rejection"


def test_reinstate_library_song_and_request_without_audio() -> None:
    songs = add_class_list()
    track_id = songs["Song 01"]
    add_request(track_id)
    with session() as db:
        track = db.get(Track, track_id)
        track.media_status = MediaStatus.PENDING_ACQUISITION
        track.media_path = None
        db.commit()
    clean_up()

    async def scenario():
        async with as_admin() as admin:
            missing = await admin.post(f"/api/media/{track_id}/reinstate")
            assert missing.json()["media_status"] == "PENDING_ACQUISITION"
            assert not missing.json()["in_request_line"]
            direct = await admin.post(f"/api/media/{songs['Song 02']}/reinstate")
            assert direct.json()["playlist_name"] == "Class Mix"
            assert not direct.json()["in_request_line"]
            assert direct.json()["restored_requests"] == 0
            assert (await admin.post(f"/api/media/{songs['Song 02']}/reinstate")).status_code == 409

    asyncio.run(scenario())
    assert saved_titles(songs["playlist"]) == [*TITLES[3:], "Song 02"]
    assert player.status()["playback_state"] == "stopped"
