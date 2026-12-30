"""노래 삭제: 관리자가 지웠거나 아쉬워요가 모인 노래를 더는 틀지 않음."""

import logging
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from backend.app.models import (
    ControlAuditLog,
    Playlist,
    PlaylistItem,
    SongRequest,
    Track,
    TrackDislike,
)
from backend.app.models.entities import MediaStatus, RequestStatus, utc_now
from backend.app.services.player import PlaybackState, PlayerError, player
from backend.app.services.request_line import queued_track_id
from backend.app.services.scheduler import schedule_runner


logger = logging.getLogger(__name__)
DISLIKES_TO_REMOVE = 8


def take_out_of_queue(*item_ids: str, keep_current: bool = False) -> bool:
    """Remove songs from the player queue. Call under playback_lock.

    With keep_current, a song that already started plays on to its end.
    """
    state = player.status()
    current = state["current_index"]
    positions = [
        position
        for position, item in enumerate(player.queue())
        if queued_track_id(item) in item_ids
    ]
    is_leaving = current in positions
    if is_leaving:
        # The playing song goes last, so that the player moves on only once.
        positions.remove(current)
    for position in reversed(positions):
        player.remove(position)
    if is_leaving and not (keep_current and state["playback_state"] != PlaybackState.STOPPED):
        player.remove(current - sum(position < current for position in positions))
        return True
    return bool(positions)


def drop_song(
    db: Session,
    track_id: UUID,
    *,
    reason: str,
    keep_pending: bool = False,
) -> Track:
    """Take a song out of every playlist and close its requests, without committing.

    The audio file stays, so an administrator can restore the song or approve a new
    request for it. With keep_pending, requests that still wait for a review stay open.
    A closed request without a reviewer is shown as a removed song, not as a rejection.
    """
    track = db.get(Track, track_id, with_for_update=True, populate_existing=True)
    # Wait for an administrator who is saving one of these playlists right now.
    db.scalars(
        select(Playlist.id)
        .where(Playlist.items.any(PlaylistItem.track_id == track_id))
        .with_for_update()
    ).all()
    db.execute(delete(PlaylistItem).where(PlaylistItem.track_id == track_id))
    open_statuses = [RequestStatus.APPROVED]
    if not keep_pending:
        open_statuses.append(RequestStatus.PENDING)
    db.execute(
        update(SongRequest)
        .where(SongRequest.track_id == track_id, SongRequest.status.in_(open_statuses))
        .values(
            status=RequestStatus.REJECTED,
            reject_reason=reason,
            reviewed_by=None,
            reviewed_at=utc_now(),
        )
    )
    db.execute(delete(TrackDislike).where(TrackDislike.track_id == track_id))
    if track.media_status == MediaStatus.READY:
        track.media_status = MediaStatus.BLOCKED
    elif track.media_status == MediaStatus.PENDING_ACQUISITION:
        track.media_status = MediaStatus.NOT_AVAILABLE
    return track


def remove_song(
    db: Session, track_id: UUID, *, action: str, reason: str, admin_id: UUID | None = None
) -> None:
    """Drop one song and write it to the history. Call under playback_lock."""
    track = drop_song(db, track_id, reason=reason)
    db.add(
        ControlAuditLog(
            admin_id=admin_id,
            action=action,
            payload={"track_id": str(track_id), "title": track.title},
        )
    )
    db.commit()
    schedule_runner.accept_removed_track(track_id)


def remove_if_disliked(db: Session, track_id: UUID) -> bool:
    """Remove a song that gathered enough dislikes. Call under playback_lock."""
    dislikes = db.scalar(
        select(func.count()).select_from(TrackDislike).where(TrackDislike.track_id == track_id)
    )
    if dislikes < DISLIKES_TO_REMOVE:
        return False
    try:
        take_out_of_queue(str(track_id))
    except PlayerError:
        logger.warning("The player is offline, so a disliked song stays in its queue.")
    remove_song(
        db,
        track_id,
        action="player.song_disliked",
        reason="아쉬워요가 많이 모여서 목록에서 빠졌어요.",
    )
    return True
