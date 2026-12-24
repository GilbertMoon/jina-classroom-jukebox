"""학생이 승인된 자기 신청곡 빼기."""

import asyncio
from uuid import UUID

from sqlalchemy import select

from backend.app.models import SongRequest, User
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.player import PlayerConnectionError, player
from backend.tests.test_main import approve_request, isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    add_request,
    as_admin,
    as_student,
    no_votes,  # noqa: F401
    queue_titles,
    saved_titles,
    session,
    signed_in,
)
from backend.tests.test_song_removal import LISTENER, add_listener, current_title, media_status


def request_id(track_id: UUID, email: str = "student@example.com") -> UUID | None:
    with session() as db:
        return db.scalar(
            select(SongRequest.id)
            .join(User, SongRequest.user_id == User.id)
            .where(SongRequest.track_id == track_id, User.email == email)
        )


def withdraw_url(track_id: UUID, email: str = "student@example.com") -> str:
    return f"/api/requests/{request_id(track_id, email)}/withdraw"


def test_student_withdraws_the_playing_song_and_the_next_one_starts() -> None:
    songs = add_playlist(["A", "B", "C"])
    add_request(songs["A"])
    url = withdraw_url(songs["A"])

    async def scenario():
        async with as_student() as student, as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            before = current_title()
            withdrawn = await student.post(url)
            again = await student.post(url)
            state = player.status()
            mine = (await student.get("/api/requests/me")).json()
            shown = (await student.get("/api/requests/community")).json()
            history = (await admin.get("/api/player/operations/history")).json()["controls"]
            return before, withdrawn, again, state, mine, shown, history

    before, withdrawn, again, state, mine, shown, history = asyncio.run(scenario())
    assert before == "A"
    assert (withdrawn.status_code, withdrawn.json()) == (200, {"removed": True})
    assert again.status_code == 404
    assert (state["playback_state"], state["current_track"]["title"]) == ("playing", "B")
    assert queue_titles() == saved_titles(songs["playlist"]) == ["B", "C"]
    assert mine == shown == []
    assert history[0]["action"] == "player.song_withdrawn"
    assert media_status(songs["A"]) == MediaStatus.BLOCKED


def test_withdrawing_a_waiting_song_keeps_the_current_one_playing() -> None:
    songs = add_playlist(["A", "B", "C"])
    add_request(songs["B"])
    url = withdraw_url(songs["B"])

    async def scenario():
        async with as_student() as student, as_admin() as admin:
            await admin.post(f"/api/playlists/{songs['playlist']}/play?track_id={songs['A']}")
            return current_title(), await student.post(url)

    before, withdrawn = asyncio.run(scenario())
    assert withdrawn.json() == {"removed": True}
    assert "B" not in queue_titles()
    assert saved_titles(songs["playlist"]) == ["A", "C"]
    assert before == current_title() == "A"


def test_nobody_can_withdraw_a_song_another_person_requested() -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    add_listener()
    url = withdraw_url(songs["A"])

    async def scenario():
        async with as_admin() as admin, signed_in(*LISTENER) as listener:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            as_listener = await listener.post(url)
            as_other_admin = await admin.post(url)
            del listener.headers["X-CSRF-Token"]
            return as_listener, as_other_admin, await listener.post(url)

    as_listener, as_other_admin, without_token = asyncio.run(scenario())
    assert (as_listener.status_code, as_other_admin.status_code) == (404, 404)
    assert without_token.status_code == 403
    assert request_id(songs["A"]) is not None
    assert current_title() == "A"
    assert queue_titles() == saved_titles(songs["playlist"]) == ["A", "B"]


def test_song_stays_while_another_student_still_wants_it() -> None:
    songs = add_playlist(["A", "B"])
    add_listener()
    add_request(songs["A"])
    add_request(songs["A"], email=LISTENER[0])
    first = withdraw_url(songs["A"])
    last = withdraw_url(songs["A"], LISTENER[0])

    async def scenario():
        async with as_admin() as admin, as_student() as student, signed_in(*LISTENER) as listener:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            kept = (await student.post(first)).json()
            still = (current_title(), queue_titles(), saved_titles(songs["playlist"]))
            theirs = (await listener.get("/api/requests/me")).json()[0]["status"]
            return kept, still, theirs, (await listener.post(last)).json()

    kept, still, theirs, removed = asyncio.run(scenario())
    assert kept == {"removed": False}
    assert still == ("A", ["A", "B"], ["A", "B"])
    assert theirs == "APPROVED"
    assert removed == {"removed": True}
    assert queue_titles() == saved_titles(songs["playlist"]) == ["B"]


def test_only_approved_songs_can_be_withdrawn_and_then_requested_again() -> None:
    songs = add_playlist(["A", "B", "C"])
    add_request(songs["A"], status=RequestStatus.PENDING)
    add_request(songs["B"], status=RequestStatus.REJECTED)
    add_request(songs["C"])
    urls = [withdraw_url(songs[title]) for title in "ABC"]

    async def scenario():
        async with as_admin() as admin, as_student() as student:
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            codes = [(await student.post(url)).status_code for url in urls]
            add_request(songs["C"], status=RequestStatus.PENDING)
            approved = await approve_request(
                admin, admin.headers["X-CSRF-Token"], str(request_id(songs["C"]))
            )
            return codes, approved

    codes, approved = asyncio.run(scenario())
    assert codes == [409, 409, 200]
    assert (approved["media_status"], approved["playlist_name"]) == ("READY", "Class Mix")
    assert sorted(queue_titles()) == ["A", "B", "C"]


def test_offline_player_keeps_the_request_so_it_can_be_withdrawn_later(monkeypatch) -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    url = withdraw_url(songs["A"])

    def offline():
        raise PlayerConnectionError("offline")

    monkeypatch.setattr(player, "queue", offline)

    async def scenario():
        async with as_student() as student:
            return await student.post(url)

    assert asyncio.run(scenario()).status_code == 503
    assert request_id(songs["A"]) is not None
    assert saved_titles(songs["playlist"]) == ["A", "B"]
