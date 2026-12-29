"""신청곡 줄 · 자동 담기 · 스킵 투표 · 재생 시간."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from backend.app.api import media as media_api
from backend.app.main import app
from backend.app.models import (
    ControlAuditLog,
    Playlist,
    PlaylistItem,
    Schedule,
    SongRequest,
    SystemSetting,
    Track,
    User,
)
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.security import hash_password
from backend.app.services import player as player_service
from backend.app.services.media import MediaInspection
from backend.app.services.mpd_player import MpdPlayer, MpdSettings
from backend.app.services.player import FakePlayer, PlayerConnectionError, player
from backend.app.services.player import Track as PlayerTrack
from backend.app.services.request_line import KEY as REQUEST_LINE, join_request_line, waiting_requests
from backend.app.services.scheduler import schedule_runner
from backend.app.services import sound_watch as sound_watch_service
from backend.app.services.skip_vote import skip_vote
from backend.app.services.sound_watch import SoundWatch
from backend.tests.test_main import (
    approve_request,
    create_student_request,
    isolated_database,  # noqa: F401  (autouse fixture)
    login,
)


STUDENT_COUNT = 5


@pytest.fixture(autouse=True)
def no_votes(isolated_database):  # noqa: F811
    skip_vote.reset()
    yield
    skip_vote.reset()


def session():
    return app.state.testing_session()


def add_playlist(titles: list[str], name: str = "Class Mix", is_active: bool = True) -> dict:
    """Create ready tracks in a playlist and return ids by title."""
    with session() as db:
        admin = db.scalar(select(User).where(User.role == UserRole.ADMIN))
        tracks = []
        for title in titles:
            track_id = uuid4()
            tracks.append(
                Track(
                    id=track_id,
                    title=title,
                    duration_seconds=180,
                    media_status=MediaStatus.READY,
                    media_path=f"{track_id}.mp3",
                )
            )
        playlist = Playlist(name=name, is_active=is_active, created_by=admin.id)
        playlist.items = [
            PlaylistItem(track=track, position=index + 1) for index, track in enumerate(tracks)
        ]
        db.add(playlist)
        db.commit()
        return {"playlist": playlist.id, **{track.title: track.id for track in tracks}}


def add_request(
    track_id: UUID,
    created_at: datetime | None = None,
    status: RequestStatus = RequestStatus.APPROVED,
    email: str = "student@example.com",
) -> None:
    with session() as db:
        student = db.scalar(select(User).where(User.email == email))
        db.add(
            SongRequest(
                user_id=student.id,
                track_id=track_id,
                status=status,
                created_at=created_at or datetime.now(timezone.utc),
            )
        )
        db.commit()


def line_up_request(
    track_id: UUID, created_at: datetime | None = None, join: bool = False
) -> None:
    """Approve a request whose audio is ready, optionally while music is playing."""
    add_request(track_id, created_at)
    with session() as db:
        if join:
            assert join_request_line(db, track_id)
            return
        setting = db.get(SystemSetting, REQUEST_LINE)
        waiting = setting.value_json["track_ids"] if setting else []
        db.merge(
            SystemSetting(key=REQUEST_LINE, value_json={"track_ids": [*waiting, str(track_id)]})
        )
        db.commit()


def queue_titles() -> list[str]:
    return [item["title"] for item in player.queue()]


def saved_titles(playlist_id: UUID) -> list[str]:
    with session() as db:
        items = db.scalars(
            select(PlaylistItem)
            .where(PlaylistItem.playlist_id == playlist_id)
            .order_by(PlaylistItem.position)
        ).all()
        return [db.get(Track, item.track_id).title for item in items]


@asynccontextmanager
async def signed_in(email: str, password: str):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        client.headers["X-CSRF-Token"] = await login(client, email, password)
        yield client


def as_admin():
    return signed_in("admin@example.com", "admin-password")


def as_student():
    return signed_in("student@example.com", "student-password")


@pytest.fixture
def fake_audio(monkeypatch):
    """Replace downloading and audio analysis with tiny distinct files."""
    monkeypatch.setattr(
        media_api.manual_upload_provider,
        "inspect",
        lambda path, extension: MediaInspection(duration_seconds=120),
    )

    def download(youtube_url, destination_dir, **kwargs):
        source = Path(destination_dir) / "source.webm"
        source.write_bytes(youtube_url.encode())
        return source

    monkeypatch.setattr(media_api.ytdlp_acquisition_provider, "download_source", download)
    monkeypatch.setattr(
        media_api.audio_loudness_normalizer,
        "normalize",
        lambda source, output, extension, **kwargs: Path(output).write_bytes(
            Path(source).read_bytes() + b"-mp3"
        ),
    )


async def receive_audio(admin: AsyncClient, request_id: str) -> dict:
    approved = await approve_request(admin, admin.headers["X-CSRF-Token"], request_id)
    response = await admin.post("/api/media/ytdlp", json={"track_id": approved["track_id"]})
    assert response.status_code == 200, response.text
    return response.json()


async def request_song(student: AsyncClient, video_id: str, title: str) -> str:
    created = await create_student_request(
        student, student.headers["X-CSRF-Token"], video_id=video_id, title=title
    )
    return created["id"]


# ---------- 신청곡 줄 ----------


def test_requests_play_in_order_and_then_random() -> None:
    songs = add_playlist([*"ABCDEFGH", "Two", "One"])
    now = datetime.now(timezone.utc)
    line_up_request(songs["Two"], now)
    line_up_request(songs["One"], now - timedelta(microseconds=10))
    listened: list[tuple[str, ...]] = []

    async def scenario():
        async with as_admin() as admin:
            started = await admin.post(f"/api/playlists/{songs['playlist']}/play?shuffle=false")
            shown = (await admin.get("/api/player/queue")).json()["items"]
            order = [started.json()["current_track"]["title"]]
            while (state := player.next())["playback_state"] == "playing":
                order.append(state["current_track"]["title"])
            # 이미 나온 신청곡은 다시 틀어도 앞에 오지 않음
            replayed = await admin.post(f"/api/playlists/{songs['playlist']}/play?shuffle=false")
            return started.json(), shown, order, replayed.json(), queue_titles()

    started, shown, order, replayed, second_queue = asyncio.run(scenario())
    assert order[:2] == ["One", "Two"]
    assert sorted(order[2:]) == list("ABCDEFGH")
    assert started["shuffle"] is True
    assert [item["title"] for item in shown if item["request_priority"]] == ["Two"]
    assert (replayed["shuffle"], second_queue) == (False, [*"ABCDEFGH", "Two", "One"])
    assert saved_titles(songs["playlist"]) == [*"ABCDEFGH", "Two", "One"]
    for _ in range(6):
        fake = FakePlayer()
        fake.load_playlist([PlayerTrack(str(n), f"T{n}", "", 100) for n in range(8)])
        fake.play()
        fake.line_up([PlayerTrack("9", "New", "", 100)], shuffle=True)
        listened.append(tuple(item["title"] for item in fake.queue()))
    assert {titles[:2] for titles in listened} == {("T0", "New")}
    assert len(set(listened)) > 1


def test_new_request_waits_behind_the_current_song() -> None:
    songs = add_playlist(["A", "B", "C", "D"])
    extra = add_playlist(["New 1", "New 2"], name="Other", is_active=False)

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play?track_id={songs['C']}")
            line_up_request(extra["New 1"], join=True)
            line_up_request(extra["New 2"], join=True)
            state = (await admin.get("/api/player/status")).json()
            shuffled = queue_titles()
            # 셔플을 꺼도 신청곡은 바로 다음 차례
            await admin.put("/api/player/options", json={"shuffle": False, "repeat_mode": "off"})
            return state, shuffled, queue_titles()

    state, shuffled, in_order = asyncio.run(scenario())
    assert (state["current_track"]["title"], state["next_track"]["title"]) == ("C", "New 1")
    assert state["shuffle"] is True
    assert shuffled[:3] == ["C", "New 1", "New 2"]
    assert sorted(shuffled[3:]) == ["A", "B", "D"]
    assert in_order == ["A", "B", "C", "New 1", "New 2", "D"]


def test_students_can_see_but_not_change_the_queue() -> None:
    songs = add_playlist(["A", "B"])
    extra = add_playlist(["New"], name="Other", is_active=False)

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play?track_id={songs['A']}")
            line_up_request(extra["New"], join=True)
            for_admin = (await admin.get("/api/player/queue")).json()
        async with as_student() as student:
            page = await student.get("/student")
            seen = await student.get("/api/player/queue")
            url = f"/api/player/queue/{extra['New']}"
            changes = [await student.delete(url), await student.post(f"{url}/take-out")]
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as visitor:
            unknown = await visitor.get("/api/player/queue")
        return for_admin, page.text, seen, changes, unknown

    for_admin, page, seen, changes, unknown = asyncio.run(scenario())
    assert seen.status_code == 200
    assert seen.json() == for_admin
    assert [item["title"] for item in seen.json()["items"]] == ["A", "New", "B"]
    # 신청한 사람이나 아쉬워요 개수는 목록에 없음
    assert set(seen.json()["items"][0]) == {
        "id", "request_priority", "title", "artist", "duration_seconds", "youtube_video_id",
    }
    assert [response.status_code for response in changes] == [403, 403]
    assert unknown.status_code == 401
    assert queue_titles() == ["A", "New", "B"]
    assert 'data-student-panel="queue"' in page


def test_waiting_requests_survive_another_queue_and_a_picked_song() -> None:
    songs = add_playlist(["A", "B"])
    extra = add_playlist(["New 1", "New 2"], name="Other", is_active=False)
    line_up_request(extra["New 1"])
    line_up_request(extra["New 2"])

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play?track_id={songs['B']}")
            picked = queue_titles()
            player.next()
            await admin.post("/api/player/play-all")
            return picked, queue_titles()

    picked, after_first_request = asyncio.run(scenario())
    assert picked[:3] == ["B", "New 1", "New 2"]
    # 「New 1」은 이미 나왔으니 남은 「New 2」만 먼저
    assert after_first_request[0] == "New 2"
    assert player.status()["current_track"]["title"] == "New 2"


def test_todays_requests_come_before_older_ones() -> None:
    songs = add_playlist(["Late", "Midnight", "Noon", "Both"])
    # 서울 12월 24일 0시 = UTC 12월 23일 15시
    line_up_request(songs["Late"], datetime(2026, 12, 23, 14, 59, tzinfo=timezone.utc))
    line_up_request(songs["Noon"], datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc))
    line_up_request(songs["Midnight"], datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc))
    earlier = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)
    add_request(songs["Both"], earlier, email="another@example.com")
    line_up_request(songs["Both"], datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc))
    with session() as db:
        waiting = waiting_requests(db, datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc))
    assert [track.title for track in waiting] == ["Midnight", "Both", "Noon", "Late"]


# ---------- 음원을 받으면 저절로 담기 ----------


def test_received_requests_join_default_playlist_and_the_line(fake_audio) -> None:
    songs = add_playlist(["A", "B", "C"])

    async def scenario():
        async with as_student() as student:
            first = await request_song(student, "dQw4w9WgXcQ", "First")
            second = await request_song(student, "9bZkp7q19f0", "Second")
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            later = await receive_audio(admin, second)
            earlier = await receive_audio(admin, first)
            return later, earlier, (await admin.get("/api/player/status")).json()

    later, earlier, state = asyncio.run(scenario())
    assert (later["playlist_name"], later["in_request_line"]) == ("Class Mix", True)
    assert (earlier["playlist_name"], earlier["in_request_line"]) == ("Class Mix", True)
    assert saved_titles(songs["playlist"]) == ["A", "B", "C", "Second", "First"]
    # 듣던 곡은 그대로 두고, 먼저 신청한 순서대로 다음 차례에
    assert state["current_track"]["title"] == "A"
    assert queue_titles()[:3] == ["A", "First", "Second"]
    assert sorted(queue_titles()[3:]) == ["B", "C"]


def test_admin_chooses_where_received_requests_go(fake_audio) -> None:
    default = add_playlist(["A"])
    lunch = add_playlist(["L"], name="Lunch", is_active=False)

    async def scenario():
        async with as_student() as student:
            ids = [
                await request_song(student, video, title)
                for video, title in [
                    ("dQw4w9WgXcQ", "One"), ("9bZkp7q19f0", "Two"), ("kJQP7kiw5Fk", "Three"),
                ]
            ]
            forbidden = await student.put("/api/playlists/auto-add", json={"mode": "off"})
        async with as_admin() as admin:
            initial = (await admin.get("/api/playlists/auto-add")).json()
            missing = await admin.put(
                "/api/playlists/auto-add", json={"mode": "playlist", "playlist_id": str(uuid4())}
            )
            chosen = await admin.put(
                "/api/playlists/auto-add",
                json={"mode": "playlist", "playlist_id": str(lunch["playlist"])},
            )
            results = [await receive_audio(admin, ids[0])]
            await admin.put("/api/playlists/auto-add", json={"mode": "off"})
            results.append(await receive_audio(admin, ids[1]))
            await admin.put(
                "/api/playlists/auto-add",
                json={"mode": "playlist", "playlist_id": str(lunch["playlist"])},
            )
            lunch_titles = saved_titles(lunch["playlist"])
            await admin.delete(f"/api/playlists/{lunch['playlist']}")
            results.append(await receive_audio(admin, ids[2]))
            return forbidden, initial, missing, chosen, results, lunch_titles

    forbidden, initial, missing, chosen, results, lunch_titles = asyncio.run(scenario())
    assert forbidden.status_code == 403
    assert (initial["mode"], initial["playlist_name"]) == ("default", "Class Mix")
    assert missing.status_code == 404
    assert chosen.json()["playlist_name"] == "Lunch"
    assert [item["playlist_name"] for item in results] == ["Lunch", None, "Class Mix"]
    assert all(item["in_request_line"] for item in results)
    assert lunch_titles == ["L", "One"]
    assert saved_titles(default["playlist"]) == ["A", "Three"]


def test_audio_is_kept_when_the_player_is_offline(fake_audio, monkeypatch) -> None:
    songs = add_playlist(["A"])

    def offline():
        raise PlayerConnectionError("offline")

    async def scenario():
        async with as_student() as student:
            song = await request_song(student, "dQw4w9WgXcQ", "New")
        async with as_admin() as admin:
            with monkeypatch.context() as patch:
                patch.setattr(player, "queue", offline)
                patch.setattr(player, "status", offline)
                placed = await receive_audio(admin, song)
            # 다시 연결되면 기다리던 신청곡부터
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            return placed

    placed = asyncio.run(scenario())
    assert (placed["playlist_name"], placed["in_request_line"]) == ("Class Mix", True)
    assert saved_titles(songs["playlist"]) == ["A", "New"]
    assert queue_titles() == ["New", "A"]


def test_approving_a_song_that_already_has_audio_places_it() -> None:
    songs = add_playlist(["A", "B"], is_active=True)
    archive = add_playlist(["Known"], name="Archive", is_active=False)
    add_request(archive["Known"], status=RequestStatus.PENDING)
    with session() as db:
        request_id = str(db.scalar(select(SongRequest.id)))

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            return await approve_request(admin, admin.headers["X-CSRF-Token"], request_id)

    approved = asyncio.run(scenario())
    assert approved["media_status"] == "READY"
    assert (approved["playlist_name"], approved["in_request_line"]) == ("Class Mix", True)
    assert queue_titles() == ["A", "Known", "B"]


def test_schedule_keeps_playing_when_a_request_joins(fake_audio) -> None:
    songs = add_playlist(["A", "B"])
    now = datetime.now(timezone.utc)
    with session() as db:
        db.add(
            Schedule(
                name="All day",
                playlist_id=songs["playlist"],
                weekdays=list(range(7)),
                start_time=datetime.min.time(),
                end_time=datetime.max.time(),
                timezone="Asia/Seoul",
                volume=30,
            )
        )
        db.commit()
        schedule_runner.evaluate(now, db)
    player.next()

    async def scenario():
        async with as_student() as student:
            song = await request_song(student, "dQw4w9WgXcQ", "New")
        async with as_admin() as admin:
            await receive_audio(admin, song)

    asyncio.run(scenario())
    with session() as db:
        schedule_runner.evaluate(now + timedelta(milliseconds=1), db)
    assert player.status()["current_track"]["title"] == "B"
    assert queue_titles()[:2] == ["B", "New"]


# ---------- 스킵 투표 ----------


def add_voters() -> list[tuple[str, str]]:
    password = "voter-password"
    with session() as db:
        db.add_all(
            User(
                name=f"Voter {n}",
                email=f"voter{n}@example.com",
                role=UserRole.STUDENT,
                password_hash=hash_password(password),
            )
            for n in range(STUDENT_COUNT)
        )
        db.commit()
    return [(f"voter{n}@example.com", password) for n in range(STUDENT_COUNT)]


async def vote(client: AsyncClient, song: str, wants_skip: bool = True):
    return await client.put(
        "/api/player/skip-vote", json={"song": song, "wants_skip": wants_skip}
    )


async def current_vote(client: AsyncClient) -> dict:
    return (await client.get("/api/player/status")).json()["skip_vote"]


def test_fifth_student_vote_skips_the_song() -> None:
    songs = add_playlist(["A", "B", "C"])
    voters = add_voters()

    async def scenario():
        async with as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            song = (await current_vote(admin))["song"]
            by_admin = await vote(admin, song)
        answers = []
        for email, password in voters:
            async with signed_in(email, password) as student:
                answers.append((await vote(student, song)).json())
                # 한 사람이 여러 번 눌러도 한 표
                if len(answers) < STUDENT_COUNT:
                    assert (await vote(student, song)).json()["votes"] == len(answers)
                else:
                    late = await vote(student, song)
                    after = await current_vote(student)
        return by_admin, answers, late, after

    by_admin, answers, late, after = asyncio.run(scenario())
    assert by_admin.status_code == 403
    assert [answer["votes"] for answer in answers] == [1, 2, 3, 4, 5]
    assert [answer["skipped"] for answer in answers] == [False] * 4 + [True]
    assert player.status()["current_track"]["title"] == "B"
    assert late.status_code == 409
    assert (after["votes"], after["voted_by_me"]) == (0, False)


def test_skip_vote_can_be_undone_and_resets_with_the_song() -> None:
    songs = add_playlist(["A", "B"])

    async def scenario():
        async with as_admin() as admin, as_student() as student:
            stopped = await vote(student, "1")
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            song = (await current_vote(student))["song"]
            voted = (await vote(student, song)).json()
            seen = await current_vote(admin)
            undone = (await vote(student, song, wants_skip=False)).json()
            await vote(student, song)
            await admin.post("/api/player/control", json={"action": "next"})
            after = await current_vote(student)
            student.headers.pop("X-CSRF-Token")
            return stopped, voted, seen, undone, after, await vote(student, after["song"])

    stopped, voted, seen, undone, after, without_token = asyncio.run(scenario())
    assert stopped.status_code == 409
    assert (voted["votes"], voted["voted_by_me"]) == (1, True)
    assert (seen["votes"], seen["voted_by_me"]) == (1, False)
    assert (undone["votes"], undone["voted_by_me"]) == (0, False)
    assert after["votes"] == 0
    assert without_token.status_code == 403


def test_skip_votes_reset_when_the_same_song_starts_again() -> None:
    voter = uuid4()
    assert skip_vote.set_vote("song", {"progress_seconds": 90}, voter, True)["votes"] == 1
    assert skip_vote.observe("song", {"progress_seconds": 95}, voter)["votes"] == 1
    assert skip_vote.observe("song", {"progress_seconds": 1}, voter)["votes"] == 0


# ---------- 재생기 ----------


def test_practice_player_keeps_time_and_moves_on(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(player_service.time, "monotonic", lambda: clock[0])
    fake = FakePlayer()
    fake.load_playlist([PlayerTrack("1", "One", "", 100), PlayerTrack("2", "Two", "", 50)])
    assert fake.play()["progress_seconds"] == 0
    clock[0] += 30
    assert fake.status()["progress_seconds"] == 30
    fake.pause()
    clock[0] += 500
    assert fake.status()["progress_seconds"] == 30
    fake.play()
    clock[0] += 75
    state = fake.status()
    assert (state["current_track"]["title"], state["progress_seconds"]) == ("Two", 5)
    clock[0] += 60
    state = fake.status()
    assert (state["playback_state"], state["progress_seconds"]) == ("stopped", 0)


def test_mpd_player_lines_up_songs_without_clearing_the_queue(tmp_path) -> None:
    calls: list[tuple] = []
    songs = [
        {"id": "10", "file": "waited.mp3", "pos": "0", "prio": "255"},
        {"id": "11", "file": "known.mp3", "pos": "1"},
        {"id": "12", "file": "now.mp3", "pos": "2"},
    ]

    class QueueClient:
        def __getattr__(self, name):
            def command(*args):
                calls.append((name, *args))
                return {
                    "status": {"song": "2"},
                    "addid": "13",
                    "playlistinfo": songs,
                    "playlistid": [{"pos": "1" if args == ("11",) else "3"}],
                }.get(name)

            return command

    mpd = MpdPlayer(
        MpdSettings("127.0.0.1", 6600, None, 1, tmp_path), client_factory=QueueClient
    )
    mpd.line_up(
        [
            PlayerTrack("1", "Known", "", 100, "known.mp3"),
            PlayerTrack("2", "New", "", 100, "new.mp3"),
        ],
        shuffle=True,
    )
    assert ("prioid", 0, "10") in calls
    assert ("moveid", "11", 2) in calls and ("prioid", 255, "11") in calls
    assert ("addid", "new.mp3") in calls
    assert ("moveid", "13", 4) in calls and ("prioid", 254, "13") in calls
    assert ("random", 1) in calls
    assert not {"clear", "play", "stop"} & {call[0] for call in calls}
    assert [item["priority"] for item in mpd.queue()] == [255, 0, 0]


class StuckSpeakerClient:
    """MPD whose time stands still until its output is opened again."""

    def __init__(self, state: dict) -> None:
        self.state = state

    def __getattr__(self, name):
        return lambda *args: self.state["calls"].append((name, *args))

    def status(self):
        return {key: self.state[key] for key in ("state", "songid", "elapsed", "random")}

    def currentsong(self):
        return {"id": "7", "file": "a.mp3"}

    def outputs(self):
        return [
            {"outputid": "0", "outputenabled": "1"},
            {"outputid": "1", "outputenabled": "0"},
        ]

    def playlistinfo(self):
        return [{"id": "7", "file": "a.mp3", "prio": "255"}, {"id": "8", "file": "b.mp3"}]


@pytest.fixture
def stuck_speaker(tmp_path, monkeypatch):
    monkeypatch.setattr(sound_watch_service, "SessionLocal", app.state.testing_session)
    monkeypatch.setattr(sound_watch_service, "sound_watch", SoundWatch())
    state = {"calls": [], "state": "play", "songid": "7", "elapsed": "0.000", "random": "1"}
    player.use_backend(
        MpdPlayer(
            MpdSettings("127.0.0.1", 6600, None, 1, tmp_path),
            client_factory=lambda: StuckSpeakerClient(state),
        ),
        "mpd",
    )
    yield state
    player.use_fake()


def reopen_count(state: dict) -> int:
    return state["calls"].count(("enableoutput", "0"))


def test_stuck_speaker_is_connected_again(stuck_speaker) -> None:
    watch = SoundWatch()
    assert [watch.check(now) for now in (0, 1, 2)] == [False] * 3
    assert watch.check(3) is True
    changes = [
        call
        for call in stuck_speaker["calls"]
        if call[0] in {"pause", "disableoutput", "enableoutput", "stop", "next", "clear"}
    ]
    assert changes == [("pause", 1), ("disableoutput", "0"), ("enableoutput", "0"), ("pause", 0)]

    # It keeps trying a few times, then leaves a missing speaker alone.
    for now in range(4, 40):
        watch.check(now)
    assert reopen_count(stuck_speaker) == 3

    # The next song gets a fresh chance.
    stuck_speaker["songid"] = "8"
    for now in range(40, 44):
        watch.check(now)
    assert reopen_count(stuck_speaker) == 4


def test_moving_or_paused_song_is_left_alone(stuck_speaker) -> None:
    watch = SoundWatch()
    for now in range(10):
        stuck_speaker["elapsed"] = f"{now}.5"
        assert watch.check(now) is False
    stuck_speaker["state"] = "pause"
    assert not any(watch.check(now) for now in range(10, 20))
    stuck_speaker["state"] = "play"
    assert not any(watch.check(now) for now in (20, 21, 22))
    assert reopen_count(stuck_speaker) == 0

    player.use_fake()
    player.play()
    assert not any(watch.check(now) for now in range(30, 40))


def test_reopened_sound_is_written_to_the_history(stuck_speaker, monkeypatch) -> None:
    clock = iter(range(100, 200))
    monkeypatch.setattr(sound_watch_service, "monotonic", lambda: next(clock))
    for _ in range(4):
        sound_watch_service.run_sound_watch()
    with session() as db:
        logs = db.scalars(select(ControlAuditLog)).all()
    assert [log.action for log in logs] == ["player.sound_reconnected"]


def test_requests_stay_next_after_stop_and_play(stuck_speaker) -> None:
    """MPD forgets its random order when it stops."""
    stuck_speaker["state"] = "stop"
    player.play()
    calls = stuck_speaker["calls"]
    assert calls.index(("play",)) < calls.index(("prioid", 0, "7"))
    assert calls.index(("prioid", 0, "7")) < calls.index(("prioid", "255", "7"))
    assert not [call for call in calls if call[0] == "prioid" and call[2] == "8"]

    stuck_speaker.update(state="play", calls=[])
    player.play(1)
    assert not [call for call in stuck_speaker["calls"] if call[0] == "prioid"]


def test_failed_reconnects_are_bounded(stuck_speaker, monkeypatch) -> None:
    clock = iter(range(40))
    monkeypatch.setattr(sound_watch_service, "monotonic", lambda: next(clock))
    attempts = []

    def record_failure():
        attempts.append(1)
        raise PlayerConnectionError("No output")

    monkeypatch.setattr(player, "reopen_sound", record_failure)
    for _ in range(40):
        sound_watch_service.run_sound_watch()
    assert len(attempts) == 3
    with session() as db:
        assert db.scalar(select(ControlAuditLog)) is None


def test_progress_does_not_refill_retries_for_the_same_song(stuck_speaker) -> None:
    watch = SoundWatch()
    for now in range(40):
        stuck_speaker["elapsed"] = str(2 * (now // 5))
        watch.check(now)
    assert reopen_count(stuck_speaker) == 3


def test_emergency_blocks_speaker_recovery(stuck_speaker) -> None:
    from backend.app.services.emergency import set_emergency_stopped

    with session() as db:
        set_emergency_stopped(db, True)
        db.commit()
    watch = SoundWatch()
    for now in range(10):
        assert not watch.check(now)
    assert not any(call[0] == "pause" for call in stuck_speaker["calls"])


def test_disabled_outputs_stay_disabled(stuck_speaker, monkeypatch) -> None:
    monkeypatch.setattr(StuckSpeakerClient, "outputs", lambda self: [])
    watch = SoundWatch()
    assert not watch.check(0)
    with pytest.raises(PlayerConnectionError):
        watch.check(3)
    assert not any(call[0] == "pause" for call in stuck_speaker["calls"])
