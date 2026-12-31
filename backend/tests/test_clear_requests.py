"""학생이 자기 신청 목록에서 끝난 신청 지우기."""

import asyncio

from sqlalchemy import select

from backend.app.models import SongRequest, Track, User
from backend.app.models.entities import RequestStatus
from backend.tests.test_main import isolated_database  # noqa: F401
from backend.tests.test_song_queue import (
    add_playlist,
    add_request,
    as_admin,
    as_student,
    no_votes,  # noqa: F401
    session,
    signed_in,
)
from backend.tests.test_song_removal import LISTENER, add_listener
from backend.tests.test_song_withdrawal import request_id

CLEAR = "/api/requests/me/clear"


async def my_titles(client) -> list[str]:
    return sorted(item["title"] for item in (await client.get("/api/requests/me")).json())


def set_status(track_id, status: RequestStatus, *, reviewed: bool = False) -> None:
    with session() as db:
        item = db.scalar(select(SongRequest).where(SongRequest.track_id == track_id))
        item.status = status
        if reviewed:
            item.reviewed_by = db.scalar(select(User.id).where(User.email == "admin@example.com"))
        db.commit()


def test_student_clears_only_finished_requests() -> None:
    songs = add_playlist(["Playing", "Waiting", "Removed", "Rejected"])
    names = ["Playing", "Waiting", "Removed", "Rejected"]
    for name in names:
        add_request(songs[name])
    set_status(songs["Waiting"], RequestStatus.PENDING)
    set_status(songs["Removed"], RequestStatus.REJECTED)
    set_status(songs["Rejected"], RequestStatus.REJECTED, reviewed=True)
    ids = [str(request_id(songs[name])) for name in names]

    async def scenario():
        async with as_student() as student, as_admin() as admin:
            one = await student.post(CLEAR, json={"request_ids": [ids[2]]})
            after_one = await my_titles(student)
            every = await student.post(CLEAR, json={"request_ids": ids})
            again = await student.post(CLEAR, json={"request_ids": ids})
            shown = {item["title"]: item["taken_off"] for item in (await admin.get("/api/requests")).json()}
            return one, after_one, every, again, await my_titles(student), shown

    one, after_one, every, again, left, shown = asyncio.run(scenario())
    assert (one.status_code, one.json()) == (200, {"cleared": 1})
    assert after_one == ["Playing", "Rejected", "Waiting"]
    # 나오는 노래와 승인을 기다리는 신청은 같이 보내도 남음
    assert (every.json(), again.json()) == ({"cleared": 1}, {"cleared": 0})
    assert left == ["Playing", "Waiting"]
    # 관리자에게는 그대로 보여서 다시 넣을 수 있음
    assert shown == {"Playing": False, "Waiting": False, "Removed": True, "Rejected": False}


def test_other_people_cannot_clear_my_requests() -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    add_listener()
    set_status(songs["A"], RequestStatus.REJECTED)
    body = {"request_ids": [str(request_id(songs["A"]))]}

    async def scenario():
        async with as_student() as student, as_admin() as admin, signed_in(*LISTENER) as listener:
            blocked = await student.post(CLEAR, json=body, headers={"X-CSRF-Token": "invalid"})
            others = [(await client.post(CLEAR, json=body)).json() for client in (admin, listener)]
            nothing = await student.post(CLEAR, json={"request_ids": []})
            return blocked, others, nothing, await my_titles(student)

    blocked, others, nothing, left = asyncio.run(scenario())
    assert blocked.status_code == 403
    assert others == [{"cleared": 0}, {"cleared": 0}]
    assert nothing.status_code == 422
    assert left == ["A"]


def test_cleared_song_comes_back_when_restored_or_requested_again() -> None:
    songs = add_playlist(["A", "B"])
    add_request(songs["A"])
    with session() as db:
        db.get(Track, songs["A"]).youtube_video_id = "dQw4w9WgXcQ"
        db.commit()
    body = {"request_ids": [str(request_id(songs["A"]))]}

    async def scenario():
        async with as_student() as student, as_admin() as admin:
            queue = f"/api/player/queue/{songs['A']}"
            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            assert (await admin.delete(queue)).status_code == 200
            assert (await student.post(CLEAR, json=body)).json() == {"cleared": 1}
            cleared = await my_titles(student)
            assert (await admin.post(f"/api/media/{songs['A']}/reinstate")).status_code == 200
            restored = await my_titles(student)

            await admin.post(f"/api/playlists/{songs['playlist']}/play")
            assert (await admin.delete(queue)).status_code == 200
            assert (await student.post(CLEAR, json=body)).json() == {"cleared": 1}
            requested = await student.post("/api/requests", json={
                "youtube_url": "https://youtu.be/dQw4w9WgXcQ", "title": "A",
            })
            return cleared, restored, requested, await my_titles(student)

    cleared, restored, requested, mine = asyncio.run(scenario())
    assert cleared == []
    assert restored == ["A"]
    assert (requested.status_code, requested.json()["status"]) == (201, "PENDING")
    assert mine == ["A"]
