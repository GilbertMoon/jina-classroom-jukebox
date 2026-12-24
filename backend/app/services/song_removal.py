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


def take_out_of_queue(item_id: str, *, keep_current: bool = False) -> bool:
    """Remove a song from the player queue. Call under playback_lock.

    With keep_current, a song that already started plays on to its end.
    """
    kept = None
    if keep_current:
        state = player.status()
        if state["playback_state"] != PlaybackState.STOPPED:
            kept = state["current_index"]
    positions = [
        position
        for position, item in enumerate(player.queue())
        if queued_track_id(item) == item_id and position != kept
    ]
    for position in reversed(positions):
        player.remove(position)
    return bool(positions)


def remove_song(
    db: Session, track_id: UUID, *, action: str, reason: str, admin_id: UUID | None = None
) -> None:
    """Take a song out of every playlist and close its requests.

    The audio file stays, so an administrator can restore the song or approve a new
    request for it. Call under playback_lock.
    """
    track = db.get(Track, track_id, with_for_update=True, populate_existing=True)
    # Wait for an administrator who is saving one of these playlists right now.
    db.scalars(
        select(Playlist.id)
        .where(Playlist.items.any(PlaylistItem.track_id == track_id))
        .with_for_update()
    ).all()
    db.execute(delete(PlaylistItem).where(PlaylistItem.track_id == track_id))
    db.execute(
        update(SongRequest)
        .where(SongRequest.track_id == track_id, SongRequest.status != RequestStatus.REJECTED)
        .values(
            status=RequestStatus.REJECTED,
            reject_reason=reason,
            reviewed_by=admin_id,
            reviewed_at=utc_now(),
        )
    )
    db.execute(delete(TrackDislike).where(TrackDislike.track_id == track_id))
    if track.media_status == MediaStatus.READY:
        track.media_status = MediaStatus.BLOCKED
    elif track.media_status == MediaStatus.PENDING_ACQUISITION:
        track.media_status = MediaStatus.NOT_AVAILABLE
    db.add(
        ControlAuditLog(
            admin_id=admin_id,
            action=action,
            payload={"track_id": str(track_id), "title": track.title},
        )
    )
    db.commit()
    schedule_runner.accept_removed_track(track_id)


def dislike_counts(db: Session) -> dict[UUID, int]:
    """Count dislikes per song. Only administrators may see the result."""
    return dict(
        db.execute(
            select(TrackDislike.track_id, func.count()).group_by(TrackDislike.track_id)
        ).tuples().all()
    )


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
