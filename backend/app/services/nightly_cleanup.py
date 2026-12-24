"""자정 정리: 매일 좋아요 많은 10곡만 남기고, 새 신청곡으로 다시 채워 나감."""

from datetime import datetime, timezone
import logging
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal
from backend.app.models import (
    ControlAuditLog,
    Playlist,
    PlaylistItem,
    SongRequest,
    SystemSetting,
    Track,
)
from backend.app.models.entities import RequestStatus
from backend.app.services.auto_playlist import read_auto_playlist
from backend.app.services.emergency import playback_lock
from backend.app.services.player import PlayerError, player
from backend.app.services.reactions import load_likers, supporters
from backend.app.services.request_line import (
    CLASSROOM_TIMEZONE,
    leave_request_line,
    queued_track_id,
    waiting_requests,
)
from backend.app.services.scheduler import schedule_runner
from backend.app.services.song_removal import drop_song, take_out_of_queue


logger = logging.getLogger(__name__)
KEY = "nightly_cleanup"
SONGS_TO_KEEP = 10


def _most_liked(db: Session, track_ids: set[UUID]) -> list[UUID]:
    """Rank songs like the students' chart: most likes first, then the newest request."""
    requests: dict[UUID, list[SongRequest]] = {}
    for request in db.scalars(
        select(SongRequest).where(
            SongRequest.track_id.in_(track_ids), SongRequest.status != RequestStatus.REJECTED
        )
    ):
        requests.setdefault(request.track_id, []).append(request)
    likers = load_likers(db, track_ids)
    ranked = []
    for track in db.scalars(select(Track).where(Track.id.in_(track_ids))):
        group = requests.get(track.id, [])
        likes = len(supporters(group, likers.get(track.id, set())))
        newest = max((request.created_at for request in group), default=track.created_at)
        ranked.append((likes, newest, track.id))
    return [track_id for _, _, track_id in sorted(ranked, reverse=True)]


def _queued_songs() -> set[UUID]:
    songs = set()
    for item in player.queue():
        try:
            songs.add(UUID(queued_track_id(item)))
        except ValueError:
            continue  # 연습용 재생기의 예시 곡
    return songs


def keep_most_liked(db: Session) -> None:
    """Leave only the most liked songs in the current queue and the class playlist.

    Requests that have not been played yet stay, and so do songs in playlists an
    administrator made separately. Call under playback_lock.
    """
    playlist = read_auto_playlist(db).playlist or db.scalar(
        select(Playlist).where(Playlist.is_active.is_(True)).limit(1)
    )
    in_playlist: set[UUID] = set()
    elsewhere: set[UUID] = set()
    for playlist_id, track_id in db.execute(
        select(PlaylistItem.playlist_id, PlaylistItem.track_id)
    ):
        is_class_list = playlist is not None and playlist_id == playlist.id
        (in_playlist if is_class_list else elsewhere).add(track_id)

    ranking = _most_liked(db, in_playlist | (_queued_songs() - elsewhere))
    waiting = {UUID(track.id) for track in waiting_requests(db)}
    leaving = [track_id for track_id in ranking[SONGS_TO_KEEP:] if track_id not in waiting]
    if not leaving:
        return

    take_out_of_queue(*(str(track_id) for track_id in leaving))
    for track_id in leaving:
        if track_id in elsewhere:
            db.execute(
                delete(PlaylistItem).where(
                    PlaylistItem.playlist_id == playlist.id, PlaylistItem.track_id == track_id
                )
            )
        else:
            drop_song(
                db,
                track_id,
                reason="자정 정리 때 빠졌어요. 다시 듣고 싶으면 새로 신청해 주세요.",
                keep_pending=True,
            )
    db.add(
        ControlAuditLog(
            action="player.nightly_cleanup",
            payload={"removed": [str(track_id) for track_id in leaving]},
        )
    )
    db.commit()
    for track_id in leaving:
        schedule_runner.accept_removed_track(track_id)
        leave_request_line(db, str(track_id))


def clean_up_if_due(db: Session, now: datetime) -> None:
    """Clean up once per Seoul date, also when the server was off at midnight."""
    today = now.astimezone(CLASSROOM_TIMEZONE).date().isoformat()
    setting = db.get(SystemSetting, KEY, populate_existing=True)
    if setting is not None and setting.value_json["date"] >= today:
        return
    with playback_lock:
        # 처음 배포한 날은 날짜만 적어 두고, 그날 자정부터 정리함
        if setting is not None:
            try:
                keep_most_liked(db)
            except PlayerError:
                logger.warning("The player is offline, so the nightly cleanup will be retried.")
                return
        db.merge(SystemSetting(key=KEY, value_json={"date": today}))
        db.commit()


def run_nightly_cleanup() -> None:
    with SessionLocal() as db:
        clean_up_if_due(db, datetime.now(timezone.utc))
