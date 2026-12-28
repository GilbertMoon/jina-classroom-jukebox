"""음원이 준비된 신청곡을 플레이리스트에 자동으로 담기."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from backend.app.models import (
    ControlAuditLog,
    Playlist,
    PlaylistItem,
    SongRequest,
    SystemSetting,
    Track,
)
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.emergency import playback_lock
from backend.app.services.request_line import join_request_line
from backend.app.services.scheduler import schedule_runner


KEY = "auto_playlist"
AutoPlaylistMode = Literal["default", "playlist", "off"]


@dataclass(frozen=True)
class AutoPlaylist:
    mode: AutoPlaylistMode
    playlist: Playlist | None


@dataclass(frozen=True)
class PlacedTrack:
    playlist_name: str | None = None
    in_request_line: bool = False


def read_auto_playlist(db: Session) -> AutoPlaylist:
    """Return where ready requests go. A deleted choice falls back to the default list."""
    setting = db.get(SystemSetting, KEY, populate_existing=True)
    value = setting.value_json if setting else {}
    if value.get("mode") == "off":
        return AutoPlaylist("off", None)
    if value.get("mode") == "playlist":
        playlist = db.get(Playlist, UUID(value["playlist_id"]))
        if playlist is not None:
            return AutoPlaylist("playlist", playlist)
    return AutoPlaylist(
        "default", db.scalar(select(Playlist).where(Playlist.is_active.is_(True)).limit(1))
    )


def save_auto_playlist(db: Session, mode: AutoPlaylistMode, playlist_id: UUID | None) -> None:
    value = {"mode": mode}
    if mode == "playlist":
        value["playlist_id"] = str(playlist_id)
    db.merge(SystemSetting(key=KEY, value_json=value))


def _append_to_playlist(
    db: Session, playlist_id: UUID, track_id: UUID, admin_id: UUID
) -> str | None:
    playlist = db.scalar(
        select(Playlist)
        .options(selectinload(Playlist.items))
        .where(Playlist.id == playlist_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if playlist is None:
        return None
    name = playlist.name
    if any(item.track_id == track_id for item in playlist.items):
        db.rollback()
        return name
    position = max((item.position for item in playlist.items), default=0) + 1
    playlist.items.append(PlaylistItem(track_id=track_id, position=position))
    db.add(
        ControlAuditLog(
            admin_id=admin_id,
            action="playlist.items.auto_add",
            payload={"playlist_id": str(playlist_id), "track_id": str(track_id)},
        )
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        return None
    schedule_runner.accept_added_track(playlist_id, track_id)
    return name


def append_to_auto_playlist(db: Session, track_id: UUID, admin_id: UUID) -> str | None:
    """Append to the configured list if enabled. Call under playback_lock."""
    choice = read_auto_playlist(db)
    if choice.playlist is None:
        return None
    return _append_to_playlist(db, choice.playlist.id, track_id, admin_id)


def place_ready_track(db: Session, track_id: UUID, admin_id: UUID) -> PlacedTrack:
    """Append a ready request to the chosen playlist and to the request line.

    The audio is already stored, so a playlist or player problem never fails the caller.
    """
    with playback_lock:
        track = db.get(Track, track_id)
        if track is None or track.media_status != MediaStatus.READY:
            return PlacedTrack()
        still_wanted = db.scalar(
            select(SongRequest.id)
            .where(
                SongRequest.track_id == track_id,
                SongRequest.status == RequestStatus.APPROVED,
            )
            .limit(1)
        )
        if still_wanted is None:
            # Dislikes removed the request while its audio was being fetched.
            track.media_status = MediaStatus.BLOCKED
            db.commit()
            return PlacedTrack()
        name = append_to_auto_playlist(db, track_id, admin_id)
        return PlacedTrack(name, join_request_line(db, track_id))
