"""지금 재생에서 노래 삭제 · 아쉬워요가 모이면 삭제 · 되살리기."""

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.app.models import Schedule, SongRequest, Track, TrackDislike, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.security import hash_password
from backend.app.services.auto_playlist import place_ready_track
from backend.app.services.mpd_player import MpdPlayer, MpdSettings
from backend.app.services.player import FakePlayer, PlayerConnectionError, player
from backend.app.services.player import Track as PlayerTrack
from backend.app.services.scheduler import schedule_runner
from backend.app.services.song_removal import DISLIKES_TO_REMOVE
from backend.tests.test_main import approve_request, isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    add_request,
    as_admin,
    as_student,
    no_votes,  # noqa: F401
    queue_titles,
    request_song,
    saved_titles,
    session,
    signed_in,
)


LISTENER = ("listener@example.com", "listener-password")


def add_listener() -> None:
    with session() as db:
        db.add(User(
            name="Listener",
            email=LISTENER[0],
            role=UserRole.STUDENT,
            password_hash=hash_password(LISTENER[1]),
        ))
        db.commit()


def add_dislikes(track_id: UUID, count: int) -> None:
    with session() as db:
        for _ in range(count):
            user = User(name="Someone", email=f"{uuid4()}@example.com", role=UserRole.STUDENT)
            db.add(user)
            db.flush()
            db.add(TrackDislike(user_id=user.id, track_id=track_id))
        db.commit()


def media_status(track_id: UUID) -> MediaStatus:
    with session() as db:
        return db.get(Track, track_id).media_status


def current_title() -> str:
    return player.status()["current_track"]["title"]


# ---------- 관리자가 지금 재생에서 삭제 ----------


def test_admin_deletes_the_playing_song_and_restores_it() -> None:
    songs = add_playlist(["A", "B", "C"])
    add_request(songs["A"])

    async def scenario():
        url = f"/api/player/queue/{songs['A']}"
        async with as_student() as student:
            async with as_admin() as admin:
                await admin.post(f"/api/playlists/{songs['playlist']}/play")
                forbidden = await student.delete(url)
                deleted = await admin.delete(url)
                again = await admin.delete(url)
                left = (queue_titles(), saved_titles(songs["playlist"]))
                mine = (await student.get("/api/requests/me")).json()[0]
                shown = (await student.get("/api/requests/community")).json()
                await admin.post("/api/player/play-all")
                without_a = queue_titles()
                history = (await admin.get("/api/player/operations/history")).json()
                restored = await admin.post(f"/api/media/{songs['A']}/restore")
                restored_again = await admin.post(f"/api/media/{songs['A']}/restore")
                await admin.post("/api/player/play-all")
                return (forbidden, deleted, again, left, mine, shown, without_a,
                        history, restored, restored_again, queue_titles())

    (forbidden, deleted, again, left, mine, shown, without_a,
     history, restored, restored_again, with_a) = asyncio.run(scenario())
    assert forbidden.status_code == 403
    assert deleted.status_code == 200
    assert deleted.json()["playback_state"] == "playing"
    assert deleted.json()["current_track"]["title"] == "B"
    assert again.status_code == 404
    assert left == (["B", "C"], ["B", "C"])
    # 학생에게는 반려가 아니라 빠진 노래로 보임
    assert (mine["status"], mine["taken_off"]) == ("REJECTED", True)
    assert "새로 신청해 주세요" in mine["reject_reason"]
    assert shown == []
    assert sorted(without_a) == ["B", "C"]
    assert "player.song_deleted" in [row["action"] for row in history["controls"]]
    assert (restored.status_code, restored_again.status_code) == (204, 409)
    assert sorted(with_a) == ["A", "B", "C"]


def test_deleting_a_song_does_not_restart_the_schedule() -> None:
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
    player.next()

    async def scenario():
        async with as_admin() as admin:
            return await admin.delete(f"/api/player/queue/{songs['A']}")

    assert asyncio.run(scenario()).status_code == 200
    with session() as db:
        schedule_runner.evaluate(now + timedelta(milliseconds=1), db)
    assert current_title() == "B"
    assert queue_titles() == ["B", "C"]


def test_song_without_a_library_entry_only_leaves_the_queue() -> None:
    async def scenario():
        async with as_admin() as admin:
            return await admin.delete("/api/player/queue/1")

    assert asyncio.run(scenario()).status_code == 200
    assert queue_titles() == ["Campus Loop", "After Class"]


# ---------- 아쉬워요 ----------


def test_eighth_dislike_removes_the_song_and_approval_brings_it_back() -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    add_listener()
    add_dislikes(songs["A"], DISLIKES_TO_REMOVE - 2)
    url = f"/api/requests/tracks/{songs['A']}/dislike"

    async def scenario():
        async with as_admin() as admin, as_student() as student, signed_in(*LISTENER) as listener:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            seventh = await listener.put(url)
            repeated = await listener.put(url)
            before = (await listener.get("/api/requests/community")).json()[0]
            playing = (await listener.get("/api/player/status")).json()
            counted = (
                (await admin.get("/api/requests/community")).json()[0]["dislike_count"],
                (await admin.get("/api/requests")).json()[0]["dislike_count"],
                (await admin.get("/api/player/status")).json()["dislike_counts"],
            )
            still_there = queue_titles()
            eighth = await admin.put(url)
            left = (queue_titles(), saved_titles(songs["playlist"]), current_title())
            shown = (await listener.get("/api/requests/community")).json()
            mine = (await student.get("/api/requests/me")).json()[0]
            history = (await admin.get("/api/player/operations/history")).json()["controls"]
            blocked = media_status(songs["A"])
            requested = await student.post("/api/requests", json={
                "youtube_url": "https://youtu.be/dQw4w9WgXcQ", "title": "Other",
            })
            assert requested.status_code == 201
            with session() as db:
                old = db.scalar(select(SongRequest).where(SongRequest.track_id == songs["A"]))
                old.status = RequestStatus.PENDING
                db.commit()
                old_id = old.id
            approved = await approve_request(admin, admin.headers["X-CSRF-Token"], str(old_id))
            once_more = await listener.put(url)
            return (seventh, repeated, before, playing, counted, still_there, eighth, left, shown,
                    mine, history, blocked, approved, once_more)

    (seventh, repeated, before, playing, counted, still_there, eighth, left, shown,
     mine, history, blocked, approved, once_more) = asyncio.run(scenario())
    assert seventh.json() == repeated.json() == {
        "track_id": str(songs["A"]), "like_count": 1, "liked_by_me": False,
        "disliked_by_me": True, "removed": False,
    }
    # 개수는 관리자에게만 나옴
    assert before["dislike_count"] is None and before["disliked_by_me"] is True
    assert "dislike_counts" not in playing
    assert counted == (7, 7, {str(songs["A"]): 7})
    assert playing["reactions"] == {
        "track_id": str(songs["A"]), "requested_by_me": False, "like_count": 1,
        "liked_by_me": False, "disliked_by_me": True, "dislike_count": None,
    }
    assert still_there == ["A", "B"]
    assert eighth.json()["removed"] is True
    assert left == (["B"], ["B"], "B")
    assert shown == []
    assert (mine["status"], mine["reject_reason"]) == (
        "REJECTED", "아쉬워요가 많이 모여서 목록에서 빠졌어요."
    )
    assert history[0]["action"] == "player.song_disliked"
    assert blocked == MediaStatus.BLOCKED
    assert (approved["media_status"], approved["playlist_name"]) == ("READY", "Class Mix")
    assert once_more.json()["removed"] is False
    assert sorted(queue_titles()) == ["A", "B"]


def test_like_and_dislike_replace_each_other() -> None:
    songs = add_playlist(["A"])
    add_request(songs["A"])
    add_listener()
    base = f"/api/requests/tracks/{songs['A']}"

    async def scenario():
        async with as_student() as student, signed_in(*LISTENER) as listener:
            liked = (await listener.put(f"{base}/like")).json()["like_count"]
            disliked = (await listener.put(f"{base}/dislike")).json()
            await listener.put(f"{base}/like")
            after_like = (await listener.get("/api/requests/community")).json()[0]
            await listener.put(f"{base}/dislike")
            undone = (await listener.delete(f"{base}/dislike")).json()
            own = await student.put(f"{base}/dislike")
            unknown = await listener.put(f"/api/requests/tracks/{uuid4()}/dislike")
            return liked, disliked, after_like, undone, own, unknown

    liked, disliked, after_like, undone, own, unknown = asyncio.run(scenario())
    assert liked == 2
    assert (disliked["like_count"], disliked["liked_by_me"]) == (1, False)
    assert (after_like["liked_by_me"], after_like["disliked_by_me"]) == (True, False)
    assert undone["disliked_by_me"] is False
    assert (own.status_code, unknown.status_code) == (409, 404)
    with session() as db:
        assert db.scalar(select(func.count()).select_from(TrackDislike)) == 0


def test_everyone_sees_reactions_to_the_current_song() -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    add_listener()

    def base(name: str) -> str:
        return f"/api/requests/tracks/{songs[name]}"

    async def reactions(client):
        return (await client.get("/api/player/status")).json()["reactions"]

    async def scenario():
        async with as_admin() as admin, as_student() as student, signed_in(*LISTENER) as listener:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            await listener.put(f"{base('A')}/like")
            liked = [await reactions(client) for client in (listener, student, admin)]
            await listener.put(f"{base('A')}/dislike")
            disliked = [await reactions(client) for client in (listener, student, admin)]
            # B 는 신청 없이 올린 곡
            await admin.post("/api/player/control", json={"action": "next"})
            untouched = await reactions(listener)
            saved = await listener.put(f"{base('B')}/like")
            return liked, disliked, untouched, saved, await reactions(student)

    liked, disliked, untouched, saved, seen = asyncio.run(scenario())
    fields = ("requested_by_me", "like_count", "liked_by_me", "disliked_by_me", "dislike_count")

    def pick(item):
        return tuple(item[field] for field in fields)

    assert [pick(item) for item in liked] == [
        (False, 2, True, False, None), (True, 2, True, False, None), (False, 2, False, False, 0),
    ]
    assert [pick(item) for item in disliked] == [
        (False, 1, False, True, None), (True, 1, True, False, None), (False, 1, False, False, 1),
    ]
    assert (untouched["track_id"], pick(untouched)) == (
        str(songs["B"]), (False, 0, False, False, None)
    )
    assert saved.json()["like_count"] == 1
    assert pick(seen) == (False, 1, False, False, None)


def test_disliked_request_without_audio_leaves_the_list() -> None:
    add_listener()

    async def scenario():
        async with as_student() as student, signed_in(*LISTENER) as listener:
            await request_song(student, "dQw4w9WgXcQ", "Waiting")
            track_id = (await listener.get("/api/requests/community")).json()[0]["track_id"]
            add_dislikes(UUID(track_id), DISLIKES_TO_REMOVE - 1)
            removed = await listener.put(f"/api/requests/tracks/{track_id}/dislike")
            return track_id, removed, (await listener.get("/api/requests/community")).json()

    track_id, removed, shown = asyncio.run(scenario())
    assert removed.json()["removed"] is True
    assert shown == []
    assert media_status(UUID(track_id)) == MediaStatus.NOT_AVAILABLE


def test_offline_player_does_not_keep_a_disliked_song(monkeypatch) -> None:
    songs = add_playlist(["A", "B"])
    add_listener()
    add_dislikes(songs["A"], DISLIKES_TO_REMOVE - 1)

    def offline():
        raise PlayerConnectionError("offline")

    monkeypatch.setattr(player, "queue", offline)

    async def scenario():
        async with as_admin() as admin, signed_in(*LISTENER) as listener:
            disliked = await listener.put(f"/api/requests/tracks/{songs['A']}/dislike")
            deleted = await admin.delete(f"/api/player/queue/{songs['B']}")
            return disliked, deleted

    disliked, deleted = asyncio.run(scenario())
    assert disliked.json()["removed"] is True
    assert deleted.status_code == 503
    assert saved_titles(songs["playlist"]) == ["B"]


def test_song_removed_while_its_audio_arrives_is_not_placed() -> None:
    songs = add_playlist(["A"])
    late = add_playlist(["Late"], name="Other", is_active=False)
    add_request(late["Late"], status=RequestStatus.REJECTED)
    with session() as db:
        admin = db.scalar(select(User).where(User.role == UserRole.ADMIN))
        placed = place_ready_track(db, late["Late"], admin.id)
    assert (placed.playlist_name, placed.in_request_line) == (None, False)
    assert saved_titles(songs["playlist"]) == ["A"]
    assert media_status(late["Late"]) == MediaStatus.BLOCKED


# ---------- 재생기 ----------


def practice_player(repeat_mode: str = "off", shuffle: bool = False) -> FakePlayer:
    fake = FakePlayer()
    fake.load_playlist([PlayerTrack(n, f"Song {n}", "", 100) for n in range(3)])
    fake.set_playback_options(shuffle, repeat_mode)
    return fake


@pytest.mark.parametrize("repeat_mode", ["off", "all", "one"])
def test_practice_player_moves_on_when_its_song_is_removed(repeat_mode) -> None:
    fake = practice_player(repeat_mode)
    fake.play(1)
    fake.remove(1)
    assert fake.status()["current_track"]["id"] == 2
    fake.remove(0)
    assert (fake.status()["current_track"]["id"], fake.status()["current_index"]) == (2, 0)
    assert fake.status()["playback_state"] == "playing"
    fake.remove(0)
    empty = fake.status()
    assert (empty["playback_state"], empty["queue_length"], empty["current_index"]) == (
        "stopped", 0, None
    )
    for command in (fake.play, fake.next, fake.previous, fake.pause, fake.stop):
        assert command()["queue_length"] == 0
    assert fake.set_playback_options(True, "all")["queue_length"] == 0


def test_practice_player_ends_after_removing_the_last_song_of_the_list() -> None:
    fake = practice_player()
    fake.play(2)
    fake.remove(2)
    assert fake.status()["playback_state"] == "stopped"
    looping = practice_player("all")
    looping.play(2)
    looping.remove(2)
    assert looping.status()["current_track"]["id"] == 0
    assert looping.status()["playback_state"] == "playing"


def test_removed_song_stays_away_when_shuffle_changes() -> None:
    fake = practice_player(shuffle=True)
    removed = fake.queue()[1]["id"]
    fake.remove(1)
    fake.set_playback_options(False, "off")
    assert [item["id"] for item in fake.queue()] == [n for n in range(3) if n != removed]


@pytest.mark.parametrize("single", ["0", "1"])
def test_mpd_song_removal_also_moves_on_while_repeating_one(tmp_path, single) -> None:
    calls: list[tuple] = []

    class QueueClient:
        def __getattr__(self, name):
            def command(*args):
                calls.append((name, *args))
                return {"single": single} if name == "status" else None

            return command

    MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, tmp_path), client_factory=QueueClient
    ).remove(2)
    sent = [call for call in calls if call[0] in {"single", "delete"}]
    assert sent == (
        [("delete", 2)] if single == "0" else [("single", 0), ("delete", 2), ("single", 1)]
    )
