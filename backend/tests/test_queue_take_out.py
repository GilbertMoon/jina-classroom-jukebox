"""관리자가 아직 안 나온 곡을 이번 재생 대기열에서만 빼기."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from backend.app.models import Schedule, SongRequest
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.mpd_player import MpdPlayer, MpdSettings
from backend.app.services.player import PlayerConnectionError, player
from backend.app.services.request_line import waiting_requests
from backend.app.services.scheduler import schedule_runner
from backend.tests.test_main import isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    add_request,
    as_admin,
    as_student,
    line_up_request,
    no_votes,  # noqa: F401
    queue_titles,
    saved_titles,
    session,
)
from backend.tests.test_song_removal import current_title, media_status


def take_out_url(track_id) -> str:
    return f"/api/player/queue/{track_id}/take-out"


def play_url(songs: dict) -> str:
    return f"/api/playlists/{songs['playlist']}/play?track_id={songs['A']}&shuffle=false"


@pytest.mark.parametrize("repeat_mode", ["off", "all"])
def test_next_song_leaves_only_this_queue_while_the_current_one_plays_on(repeat_mode) -> None:
    songs = add_playlist(["A", "B", "C"])
    add_request(songs["B"])

    async def scenario():
        async with as_admin() as admin:
            await admin.post(play_url(songs))
            await admin.put(
                "/api/player/options", json={"shuffle": False, "repeat_mode": repeat_mode}
            )
            before = (await admin.get("/api/player/status")).json()
            taken_out = await admin.post(take_out_url(songs["B"]))
            # 새로고침한 화면이 받는 값
            refreshed = (await admin.get("/api/player/status")).json()
            shown = (await admin.get("/api/player/queue")).json()["items"]
            history = (await admin.get("/api/player/operations/history")).json()["controls"]
            return before, taken_out, refreshed, shown, history

    before, taken_out, refreshed, shown, history = asyncio.run(scenario())
    assert (before["current_track"]["title"], before["next_track"]["title"]) == ("A", "B")
    assert taken_out.status_code == 200
    for state in (taken_out.json(), refreshed):
        assert state["playback_state"] == "playing"
        assert (state["current_track"]["title"], state["next_track"]["title"]) == ("A", "C")
        assert state["queue_length"] == 2
        assert state["queue_version"] != before["queue_version"]
    assert [item["title"] for item in shown] == ["A", "C"]
    assert history[0]["action"] == "player.song_taken_out"
    # 플레이리스트 · 라이브러리 · 신청은 그대로
    assert saved_titles(songs["playlist"]) == ["A", "B", "C"]
    assert media_status(songs["B"]) == MediaStatus.READY
    with session() as db:
        assert db.scalar(select(SongRequest.status)) == RequestStatus.APPROVED


@pytest.mark.parametrize(
    ("shuffle", "repeat_mode"), [(True, "off"), (True, "all"), (False, "all")]
)
def test_song_stays_away_until_another_queue_is_loaded(shuffle, repeat_mode) -> None:
    songs = add_playlist(["A", "B", "C", "D"])
    options = {"shuffle": shuffle, "repeat_mode": repeat_mode}

    async def scenario():
        async with as_admin() as admin:
            await admin.post(play_url(songs))
            await admin.put("/api/player/options", json=options)
            await admin.post(take_out_url(songs["B"]))
            listened = [current_title()]
            for turn in range(12):
                if turn == 6:
                    # 셔플을 바꿨다가 되돌려도 다시 섞이지 않음
                    await admin.put(
                        "/api/player/options", json={**options, "shuffle": not shuffle}
                    )
                    await admin.put("/api/player/options", json=options)
                listened.append(player.next()["current_track"]["title"])
            left = sorted(queue_titles())
            await admin.post(play_url(songs))
            return listened, left, sorted(queue_titles())

    listened, left, reloaded = asyncio.run(scenario())
    assert listened[0] == "A"
    assert set(listened) == {"A", "C", "D"}
    assert left == ["A", "C", "D"]
    assert reloaded == ["A", "B", "C", "D"]


def test_started_song_and_unknown_song_cannot_be_taken_out() -> None:
    songs = add_playlist(["A", "B"])
    other = add_playlist(["Elsewhere"], name="Other", is_active=False)

    async def scenario():
        async with as_admin() as admin, as_student() as student:
            await admin.post(play_url(songs))
            as_listener = await student.post(take_out_url(songs["B"]))
            playing = await admin.post(take_out_url(songs["A"]))
            player.pause()
            paused = await admin.post(take_out_url(songs["A"]))
            unknown = await admin.post(take_out_url(other["Elsewhere"]))
            unchanged = queue_titles()
            player.stop()
            stopped = await admin.post(take_out_url(songs["A"]))
            return as_listener, playing, paused, unknown, unchanged, stopped

    as_listener, playing, paused, unknown, unchanged, stopped = asyncio.run(scenario())
    assert as_listener.status_code == 403
    assert (playing.status_code, paused.status_code, unknown.status_code) == (409, 409, 404)
    assert playing.json()["detail"] == "이미 재생을 시작한 노래는 대기열에서 뺄 수 없습니다."
    assert unchanged == ["A", "B"]
    assert stopped.status_code == 200
    assert queue_titles() == ["B"]


def test_waiting_request_does_not_come_back_with_the_next_request() -> None:
    songs = add_playlist(["A", "B"])
    extra = add_playlist(["New 1", "New 2"], name="Other", is_active=False)

    async def scenario():
        async with as_admin() as admin:
            await admin.post(play_url(songs))
            line_up_request(extra["New 1"], join=True)
            taken_out = await admin.post(take_out_url(extra["New 1"]))
            line_up_request(extra["New 2"], join=True)
            return taken_out

    assert asyncio.run(scenario()).status_code == 200
    assert "New 1" not in queue_titles()
    assert player.status()["next_track"]["title"] == "New 2"
    with session() as db:
        assert [track.title for track in waiting_requests(db)] == ["New 2"]


def test_taking_a_song_out_does_not_restart_the_schedule() -> None:
    songs = add_playlist(["A", "B", "C"])
    now = datetime.now(timezone.utc)
    with session() as db:
        db.add(Schedule(
            name="All day",
            playlist_id=songs["playlist"],
            weekdays=list(range(7)),
            start_time=datetime.min.time(),
            end_time=datetime.max.time(),
            timezone="Asia/Seoul",
            volume=30,
        ))
        db.commit()
        schedule_runner.evaluate(now, db)

    async def scenario():
        async with as_admin() as admin:
            return await admin.post(take_out_url(songs["B"]))

    assert asyncio.run(scenario()).status_code == 200
    with session() as db:
        schedule_runner.evaluate(now + timedelta(milliseconds=1), db)
    assert current_title() == "A"
    assert queue_titles() == ["A", "C"]


def test_failed_take_out_keeps_the_song_and_explains_in_korean(monkeypatch) -> None:
    songs = add_playlist(["A", "B", "C"])

    def offline(position):
        raise PlayerConnectionError("offline")

    async def scenario():
        async with as_admin() as admin:
            await admin.post(play_url(songs))
            monkeypatch.setattr(player, "remove", offline)
            failed = await admin.post(take_out_url(songs["B"]))
            return failed, (await admin.get("/api/player/queue")).json()["items"]

    failed, shown = asyncio.run(scenario())
    assert failed.status_code == 503
    assert failed.json()["detail"] == "오디오 재생 서버에 연결할 수 없습니다."
    assert [item["title"] for item in shown] == ["A", "B", "C"]
    assert player.status()["next_track"]["title"] == "B"


def test_mpd_only_deletes_the_waiting_song(tmp_path) -> None:
    songs = add_playlist(["A", "B", "C"])
    queued = [f"{songs[title]}.mp3" for title in "ABC"]
    calls: list[tuple] = []

    class QueueClient:
        def __getattr__(self, name):
            return lambda *args: calls.append((name, *args))

        def status(self):
            return {"state": "play", "song": "0", "nextsong": "1", "single": "0"}

        def currentsong(self):
            return {"id": "1", "file": queued[0]}

        def playlistinfo(self):
            return [{"id": str(n + 1), "file": file} for n, file in enumerate(queued)]

        def delete(self, position):
            calls.append(("delete", position))
            queued.pop(position)

    async def scenario():
        async with as_admin() as admin:
            return await admin.post(take_out_url(songs["B"]))

    player.use_backend(
        MpdPlayer(
            MpdSettings("127.0.0.1", 6600, None, 1, tmp_path), client_factory=QueueClient
        ),
        "mpd",
    )
    try:
        state = asyncio.run(scenario()).json()
    finally:
        player.use_fake()
    assert ("delete", 1) in calls
    assert not {"play", "pause", "stop", "next", "clear"} & {call[0] for call in calls}
    assert (state["current_track"]["title"], state["next_track"]["title"]) == ("A", "C")
