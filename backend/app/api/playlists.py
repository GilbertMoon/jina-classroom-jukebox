from threading import Lock
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from backend.app.api.player import (
    playlist_tracks,
    start_queue,
)
from backend.app.auth_dependencies import (
    AdminUser,
    AdminUserWithCsrf,
    CurrentUser,
    DatabaseSession,
)
from backend.app.models import ControlAuditLog, Playlist, PlaylistItem, Schedule, Track
from backend.app.models.entities import MediaStatus
from backend.app.services.auto_playlist import (
    AutoPlaylistMode,
    read_auto_playlist,
    save_auto_playlist,
)
from backend.app.services.emergency import is_emergency_stopped, playback_lock


router = APIRouter(prefix="/api/playlists", tags=["playlists"])
playlist_activation_lock = Lock()


class CreatePlaylist(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("플레이리스트 이름을 입력해 주세요.")
        return cleaned


class UpdatePlaylistItems(BaseModel):
    track_ids: list[UUID] = Field(max_length=200)


class PlaylistTrackResponse(BaseModel):
    id: UUID
    position: int
    title: str
    artist_or_channel: str | None
    duration_seconds: int | None


class PlaylistResponse(BaseModel):
    id: UUID
    name: str
    description: str | None
    is_active: bool
    total_duration_seconds: int
    items: list[PlaylistTrackResponse]


def response_from_playlist(playlist: Playlist) -> PlaylistResponse:
    ordered_items = sorted(playlist.items, key=lambda item: item.position)
    return PlaylistResponse(
        id=playlist.id,
        name=playlist.name,
        description=playlist.description,
        is_active=playlist.is_active,
        total_duration_seconds=sum(item.track.duration_seconds or 0 for item in ordered_items),
        items=[
            PlaylistTrackResponse(
                id=item.track.id,
                position=item.position,
                title=item.track.title,
                artist_or_channel=item.track.artist_or_channel,
                duration_seconds=item.track.duration_seconds,
            )
            for item in ordered_items
        ],
    )


def playlist_query():
    return select(Playlist).options(
        selectinload(Playlist.items).selectinload(PlaylistItem.track)
    )


@router.get("", response_model=list[PlaylistResponse])
async def list_playlists(user: CurrentUser, db: DatabaseSession):
    playlists = db.scalars(
        playlist_query().order_by(Playlist.is_active.desc(), Playlist.created_at.desc())
    ).all()
    return [response_from_playlist(playlist) for playlist in playlists]


@router.post("", response_model=PlaylistResponse, status_code=status.HTTP_201_CREATED)
async def create_playlist(
    payload: CreatePlaylist,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    duplicate = db.scalar(
        select(Playlist).where(func.lower(Playlist.name) == payload.name.lower())
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="같은 이름의 플레이리스트가 이미 있습니다.",
        )
    playlist = Playlist(
        name=payload.name,
        description=(payload.description or "").strip() or None,
        created_by=user.id,
        items=[],
    )
    try:
        db.add(playlist)
        db.flush()
        db.add(
            ControlAuditLog(
                admin_id=user.id,
                action="playlist.create",
                payload={"playlist_id": str(playlist.id), "name": playlist.name},
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="같은 이름의 플레이리스트가 이미 있습니다.",
        ) from exc
    return response_from_playlist(playlist)


class AutoPlaylistRequest(BaseModel):
    mode: AutoPlaylistMode
    playlist_id: UUID | None = None


def auto_playlist_response(db) -> dict:
    choice = read_auto_playlist(db)
    return {
        "mode": choice.mode,
        "playlist_id": choice.playlist.id if choice.playlist else None,
        "playlist_name": choice.playlist.name if choice.playlist else None,
    }


@router.get("/auto-add")
async def get_auto_playlist(user: AdminUser, db: DatabaseSession):
    return auto_playlist_response(db)


@router.put("/auto-add")
async def update_auto_playlist(
    payload: AutoPlaylistRequest, user: AdminUserWithCsrf, db: DatabaseSession
):
    """Choose where approved requests go once their audio is ready."""
    if payload.mode == "playlist" and (
        payload.playlist_id is None or db.get(Playlist, payload.playlist_id) is None
    ):
        raise HTTPException(404, "플레이리스트를 찾을 수 없습니다.")
    save_auto_playlist(db, payload.mode, payload.playlist_id)
    db.add(ControlAuditLog(admin_id=user.id, action="playlist.auto_add.update", payload={
        "mode": payload.mode,
        "playlist_id": str(payload.playlist_id) if payload.mode == "playlist" else None,
    }))
    db.commit()
    return auto_playlist_response(db)


@router.put("/{playlist_id}", response_model=PlaylistResponse)
async def update_playlist(
    playlist_id: UUID, payload: CreatePlaylist, user: AdminUserWithCsrf, db: DatabaseSession
):
    playlist = db.scalar(playlist_query().where(Playlist.id == playlist_id))
    if playlist is None:
        raise HTTPException(404, "플레이리스트를 찾을 수 없습니다.")
    if db.scalar(select(Playlist.id).where(
        Playlist.id != playlist_id, func.lower(Playlist.name) == payload.name.lower()
    )) is not None:
        raise HTTPException(409, "같은 이름의 플레이리스트가 이미 있습니다.")
    playlist.name = payload.name
    playlist.description = (payload.description or "").strip() or None
    db.add(ControlAuditLog(admin_id=user.id, action="playlist.update", payload={
        "playlist_id": str(playlist_id), "name": playlist.name,
    }))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "같은 이름의 플레이리스트가 이미 있습니다.") from exc
    return response_from_playlist(playlist)


@router.delete("/{playlist_id}", status_code=204)
async def delete_playlist(playlist_id: UUID, user: AdminUserWithCsrf, db: DatabaseSession):
    playlist = db.get(Playlist, playlist_id)
    if playlist is None:
        raise HTTPException(404, "플레이리스트를 찾을 수 없습니다.")
    if db.scalar(select(Schedule.id).where(Schedule.playlist_id == playlist_id).limit(1)):
        raise HTTPException(409, "연결된 스케줄을 먼저 변경하거나 삭제해 주세요.")
    db.add(ControlAuditLog(admin_id=user.id, action="playlist.delete", payload={
        "playlist_id": str(playlist_id), "name": playlist.name,
    }))
    db.delete(playlist)
    db.commit()
    return Response(status_code=204)


@router.put("/{playlist_id}/items", response_model=PlaylistResponse)
async def replace_playlist_items(
    playlist_id: UUID,
    payload: UpdatePlaylistItems,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    playlist = db.scalar(
        playlist_query().where(Playlist.id == playlist_id).with_for_update()
    )
    if playlist is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="플레이리스트를 찾을 수 없습니다.",
        )
    if len(payload.track_ids) != len(set(payload.track_ids)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="같은 곡을 한 플레이리스트에 중복 편성할 수 없습니다.",
        )

    tracks = db.scalars(select(Track).where(Track.id.in_(payload.track_ids))).all()
    tracks_by_id = {track.id: track for track in tracks}
    if len(tracks_by_id) != len(payload.track_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="선택한 곡 중 찾을 수 없는 곡이 있습니다.",
        )
    if any(track.media_status != MediaStatus.READY for track in tracks):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="재생 준비가 끝난 곡만 편성할 수 있습니다.",
        )

    playlist.items.clear()
    db.flush()
    playlist.items.extend(
        PlaylistItem(track=tracks_by_id[track_id], position=index)
        for index, track_id in enumerate(payload.track_ids, start=1)
    )
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="playlist.items.update",
            payload={
                "playlist_id": str(playlist.id),
                "track_ids": [str(track_id) for track_id in payload.track_ids],
            },
        )
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="플레이리스트 편성이 동시에 변경되었습니다. 다시 시도해 주세요.",
        ) from exc
    return response_from_playlist(playlist)


@router.post("/{playlist_id}/activate", response_model=PlaylistResponse)
async def activate_playlist(
    playlist_id: UUID,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    with playlist_activation_lock:
        db.scalars(select(Playlist.id).order_by(Playlist.id).with_for_update()).all()
        playlist = db.scalar(playlist_query().where(Playlist.id == playlist_id))
        if playlist is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="플레이리스트를 찾을 수 없습니다.",
            )
        if not playlist.items:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="곡이 없는 플레이리스트는 활성화할 수 없습니다.",
            )

        db.execute(update(Playlist).values(is_active=False))
        playlist.is_active = True
        db.add(
            ControlAuditLog(
                admin_id=user.id,
                action="playlist.activate",
                payload={"playlist_id": str(playlist.id)},
            )
        )
        db.commit()
        return response_from_playlist(playlist)


@router.post("/{playlist_id}/play")
def play_playlist_now(
    playlist_id: UUID,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    track_id: UUID | None = None,
    shuffle: bool | None = None,
):
    playlist = db.scalar(playlist_query().where(Playlist.id == playlist_id))
    if playlist is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="플레이리스트를 찾을 수 없습니다.",
        )
    if not playlist.items:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="곡이 없는 플레이리스트는 재생할 수 없습니다.",
        )

    with playback_lock:
        if is_emergency_stopped(db):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="비상 정지를 먼저 해제해 주세요.",
            )
        result = start_queue(db, playlist_tracks(playlist), playlist.name, track_id, shuffle)

    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="playlist.play",
            payload={
                "playlist_id": str(playlist.id),
                "name": playlist.name,
                "track_count": len(playlist.items),
                "start_track": str(track_id) if track_id else None,
            },
        )
    )
    db.commit()
    return result
