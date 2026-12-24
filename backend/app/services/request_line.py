"""신청곡 줄: 새 신청곡을 순서대로 먼저 틀고, 다 나오면 나머지를 랜덤으로 재생."""

from dataclasses import dataclass
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import SongRequest, SystemSetting
from backend.app.models import Track as TrackModel
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.player import PlayerError, player
from backend.app.services.player import Track as PlayerTrack


KEY = "request_line"
CLASSROOM_TIMEZONE = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True)
class LoadedQueue:
    first: PlayerTrack
    position: int | None
    has_requests: bool
    waiting: list[PlayerTrack]


def player_track(track: TrackModel) -> PlayerTrack:
    return PlayerTrack(
        id=str(track.id),
        title=track.title,
        artist=track.artist_or_channel or "가수 미입력",
        duration_seconds=track.duration_seconds or 0,
        media_path=track.media_path,
    )


def queued_track_id(item: dict[str, Any]) -> str:
    """Media files are named after their track, which survives a web restart."""
    stem = Path(str(item.get("media_path") or "")).stem
    try:
        return str(UUID(stem))
    except ValueError:
        return str(item.get("id"))


def _read(db: Session) -> list[str]:
    setting = db.get(SystemSetting, KEY, populate_existing=True)
    return list(setting.value_json.get("track_ids", [])) if setting else []


def _save(db: Session, track_ids: list[str]) -> None:
    if track_ids != _read(db):
        db.merge(SystemSetting(key=KEY, value_json={"track_ids": track_ids}))
        db.commit()


def _in_playing_order(
    db: Session, track_ids: list[str], now: datetime | None = None
) -> list[PlayerTrack]:
    """Requests of the current Seoul date come first, then older ones, by request time."""
    ids = [UUID(track_id) for track_id in track_ids]
    local_now = (now or datetime.now(timezone.utc)).astimezone(CLASSROOM_TIMEZONE)
    today = datetime.combine(local_now.date(), time.min, CLASSROOM_TIMEZONE)
    requested: dict[UUID, tuple[bool, datetime]] = {}
    for track_id, created_at in db.execute(
        select(SongRequest.track_id, SongRequest.created_at)
        .where(SongRequest.track_id.in_(ids), SongRequest.status == RequestStatus.APPROVED)
        .order_by(SongRequest.created_at)
    ):
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        is_old = created_at < today
        if track_id not in requested or (requested[track_id][0] and not is_old):
            requested[track_id] = (is_old, created_at)
    tracks = db.scalars(
        select(TrackModel).where(
            TrackModel.id.in_(requested), TrackModel.media_status == MediaStatus.READY
        )
    ).all()
    return [player_track(t) for t in sorted(tracks, key=lambda t: (*requested[t.id], t.id))]


def _still_waiting(db: Session) -> list[str]:
    """Drop requests that already had their turn. The player clears a song's priority
    when it starts, so a queued request without priority has been played."""
    line = _read(db)
    if not line:
        return []
    played = {queued_track_id(item) for item in player.queue() if not item["priority"]}
    return [track_id for track_id in line if track_id not in played]


def waiting_requests(db: Session, now: datetime | None = None) -> list[PlayerTrack]:
    """Return ready requests that have not been played yet. Call under playback_lock."""
    line = _still_waiting(db)
    return _in_playing_order(db, line, now) if line else []


def join_request_line(db: Session, track_id: UUID) -> bool:
    """Line a ready request up behind the current song without interrupting it.

    From then on the player finishes the line and continues with random songs.
    Returns False when the song is the one playing now. Call under playback_lock.
    """
    joined = str(track_id)
    try:
        line = [waiting for waiting in _still_waiting(db) if waiting != joined]
        queue = player.queue()
        current = player.status()["current_index"]
        is_current = bool(queue) and current is not None and (
            queued_track_id(queue[current]) == joined
        )
        if not is_current:
            line.append(joined)
        waiting = _in_playing_order(db, line)
        if queue and not is_current:
            player.line_up(waiting, shuffle=True)
        _save(db, [track.id for track in waiting])
        return not is_current
    except PlayerError:
        # The line is kept in the database and used when playback starts again.
        _save(db, [*(waiting for waiting in _read(db) if waiting != joined), joined])
        return True


def leave_request_line(db: Session, track_id: str) -> None:
    """Forget a waiting request, so the next one in line does not bring it back."""
    _save(db, [waiting for waiting in _read(db) if waiting != track_id])


def load_queue(
    db: Session,
    tracks: list[PlayerTrack],
    name: str,
    start_id: str | None = None,
    now: datetime | None = None,
) -> LoadedQueue:
    """Replace the player queue, putting waiting requests in front.

    A song picked by the administrator still starts first. Call under playback_lock,
    then play the returned position and call follow_with_requests.
    """
    line = waiting_requests(db, now)
    _save(db, [track.id for track in line])
    waiting_ids = {track.id for track in line}
    queue = [*line, *(track for track in tracks if track.id not in waiting_ids)]
    position = next((i for i, track in enumerate(queue) if track.id == start_id), None)
    if position is None and line:
        position = 0
    first = queue[position or 0]
    player.load_playlist(queue, name)
    return LoadedQueue(
        first, position, bool(line), [track for track in line if track.id != first.id]
    )


def follow_with_requests(db: Session, loaded: LoadedQueue) -> None:
    """After the first song started, line up the other requests, then random songs."""
    if loaded.has_requests:
        player.line_up(loaded.waiting, shuffle=True)
        _save(db, [track.id for track in loaded.waiting])
