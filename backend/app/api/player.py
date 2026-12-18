from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.auth_dependencies import (
    AdminUser,
    AdminUserWithCsrf,
    CurrentUser,
    DatabaseSession,
)
from backend.app.database import get_db
from backend.app.models import (
    ControlAuditLog,
    PlaybackEvent,
    Playlist,
    PlaylistItem,
    Track as TrackModel,
)
from backend.app.models.entities import MediaStatus
from backend.app.services.emergency import (
    is_emergency_stopped, playback_lock, set_emergency_stopped,
)
from backend.app.services.player import (
    PlayerConfigurationError,
    PlayerError,
    Track as PlayerTrack,
    player,
)
from backend.app.services.scheduler import job_scheduler


router = APIRouter(prefix="/api/player", tags=["player"])

# Player backends use blocking sockets (MPD timeout up to MPD_TIMEOUT_SECONDS).
# These handlers are plain functions so FastAPI runs them in its thread pool and an
# unresponsive MPD cannot stall the event loop that serves every other request.


def run_player_command(command, *args):
    try:
        return command(*args)
    except PlayerConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="재생할 음원 경로가 MPD 음악 폴더 설정과 맞지 않습니다.",
        ) from exc
    except PlayerError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="오디오 재생 서버에 연결할 수 없습니다.",
        ) from exc


def load_playlist_tracks(playlist: Playlist) -> None:
    ordered_items = sorted(playlist.items, key=lambda item: item.position)
    player.load_playlist(
        PlayerTrack(
            id=str(item.track.id),
            title=item.track.title,
            artist=item.track.artist_or_channel or "가수 미입력",
            duration_seconds=item.track.duration_seconds or 0,
            media_path=item.track.media_path,
        )
        for item in ordered_items
    )


def ready_player_tracks(db: Session) -> list[PlayerTrack]:
    tracks = db.scalars(
        select(TrackModel)
        .where(
            TrackModel.media_status == MediaStatus.READY,
            TrackModel.media_path.is_not(None),
        )
        .order_by(TrackModel.title, TrackModel.id)
    ).all()
    if not tracks:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="재생 준비가 완료된 음원이 없습니다.",
        )
    return [
        PlayerTrack(
            id=str(track.id),
            title=track.title,
            artist=track.artist_or_channel or "가수 미입력",
            duration_seconds=track.duration_seconds or 0,
            media_path=track.media_path,
        )
        for track in tracks
    ]


def enrich_player_status(state: dict[str, Any], db: Session) -> dict[str, Any]:
    for key in ("current_track", "next_track"):
        track_info = state.get(key)
        if not isinstance(track_info, dict):
            continue
        media_path = track_info.get("media_path")
        if not media_path:
            continue
        stem = Path(str(media_path)).stem
        try:
            track_uuid = UUID(stem)
        except ValueError:
            continue
        track = db.get(TrackModel, track_uuid)
        if track is None:
            continue
        if track_info.get("title") in ("", stem, "재생 중인 곡 없음"):
            track_info["title"] = track.title
        if (
            track_info.get("artist") in ("", "가수 미입력")
            and track.artist_or_channel
        ):
            track_info["artist"] = track.artist_or_channel
    return state


class PlayerAction(StrEnum):
    PLAY = "play"
    PAUSE = "pause"
    STOP = "stop"
    NEXT = "next"


class ControlRequest(BaseModel):
    action: PlayerAction


class VolumeRequest(BaseModel):
    volume: Annotated[int, Field(ge=0, le=100)]


class MuteRequest(BaseModel):
    muted: bool


class EmergencyRequest(BaseModel):
    enabled: bool


class PlaybackOptionsRequest(BaseModel):
    shuffle: bool
    repeat_mode: Literal["off", "all", "one"]


@router.post("/play-all")
def play_all_tracks(user: AdminUserWithCsrf, db: DatabaseSession):
    with playback_lock:
        if is_emergency_stopped(db):
            raise HTTPException(409, "비상 정지를 먼저 해제해 주세요.")
        tracks = ready_player_tracks(db)
        run_player_command(player.load_playlist, tracks)
        result = enrich_player_status(run_player_command(player.play), db)
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="player.play_all",
            payload={"track_count": len(tracks)},
        )
    )
    db.commit()
    return result


@router.put("/options")
def update_playback_options(
    request: PlaybackOptionsRequest,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    with playback_lock:
        result = enrich_player_status(
            run_player_command(
                player.set_playback_options,
                request.shuffle,
                request.repeat_mode,
            ),
            db,
        )
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="player.options",
            payload={
                "shuffle": request.shuffle,
                "repeat_mode": request.repeat_mode,
            },
        )
    )
    db.commit()
    return result


@router.get("/operations")
def operations_status(user: AdminUser, db: DatabaseSession):
    try:
        player.status()
        player_status = "online" if player.backend_name == "mpd" else "simulation"
    except PlayerError:
        player_status = "offline"
    return {
        "web": "online",
        "database": "online",
        "mpd": player_status,
        "audio": "unverified",
        "scheduler": "running" if job_scheduler.running else "inactive",
        "emergency_stopped": is_emergency_stopped(db),
    }


@router.get("/operations/history")
def operations_history(user: AdminUser, db: DatabaseSession):
    controls = db.scalars(
        select(ControlAuditLog).where(ControlAuditLog.action.startswith("player."))
        .order_by(ControlAuditLog.created_at.desc()).limit(20)
    )
    events = db.scalars(
        select(PlaybackEvent).order_by(PlaybackEvent.started_at.desc()).limit(20)
    )
    return {
        "controls": [{"action": row.action, "at": row.created_at} for row in controls],
        "playback": [
            {"result": row.result, "at": row.started_at, "error_code": row.error_code}
            for row in events
        ],
    }


@router.put("/emergency")
def update_emergency(request: EmergencyRequest, user: AdminUserWithCsrf, db: DatabaseSession):
    if request.enabled:
        # Persist the emergency block immediately so concurrent or queued
        # playback checks see it even if a slow MPD command holds playback_lock.
        set_emergency_stopped(db, True)
        db.add(ControlAuditLog(admin_id=user.id, action="player.emergency_stop"))
        db.commit()
        with playback_lock:
            try:
                player.stop()
            except PlayerError as exc:
                db.add(ControlAuditLog(admin_id=user.id, action="player.emergency_failed"))
                db.commit()
                raise HTTPException(503, "재생 차단은 켜졌지만 장비 정지를 확인할 수 없습니다.") from exc
        return {"emergency_stopped": True}

    with playback_lock:
        set_emergency_stopped(db, False)
        db.add(ControlAuditLog(admin_id=user.id, action="player.emergency_release"))
        db.commit()
    return {"emergency_stopped": False}


@router.get("/status")
def read_status(user: CurrentUser, db: Session = Depends(get_db)):
    return enrich_player_status(run_player_command(player.status), db)


@router.get("/health")
def player_health(user: CurrentUser):
    try:
        current = player.status()
        return {
            "backend": player.backend_name,
            "connected": True,
            "connection": current["connection"],
        }
    except PlayerError:
        return {
            "backend": player.backend_name,
            "connected": False,
            "connection": "offline",
        }


@router.post("/control")
def control_player(
    request: ControlRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
    actions = {
        PlayerAction.PLAY: player.play,
        PlayerAction.PAUSE: player.pause,
        PlayerAction.STOP: player.stop,
        PlayerAction.NEXT: player.next,
    }
    with playback_lock:
        if request.action != PlayerAction.STOP and is_emergency_stopped(db):
            raise HTTPException(409, "비상 정지를 먼저 해제해 주세요.")
        if request.action == PlayerAction.PLAY and player.backend_name == "mpd":
            current_status = run_player_command(player.status)
            if not current_status.get("current_track", {}).get("media_path"):
                active_playlist = db.scalar(
                    select(Playlist)
                    .options(
                        selectinload(Playlist.items).selectinload(PlaylistItem.track)
                    )
                    .where(Playlist.is_active.is_(True))
                )
                if active_playlist is not None and active_playlist.items:
                    run_player_command(load_playlist_tracks, active_playlist)
                else:
                    run_player_command(player.load_playlist, ready_player_tracks(db))
        result = enrich_player_status(run_player_command(actions[request.action]), db)
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action=f"player.{request.action.value}",
            payload={"playback_state": result["playback_state"]},
        )
    )
    db.commit()
    return result


@router.put("/volume")
def update_volume(
    request: VolumeRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
    with playback_lock:
        if is_emergency_stopped(db):
            raise HTTPException(409, "비상 정지를 먼저 해제해 주세요.")
        result = enrich_player_status(
            run_player_command(player.set_volume, request.volume), db
        )
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="player.volume",
            payload={"volume": request.volume},
        )
    )
    db.commit()
    return result


@router.put("/mute")
def update_mute(
    request: MuteRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
    with playback_lock:
        if is_emergency_stopped(db) and not request.muted:
            raise HTTPException(409, "비상 정지를 먼저 해제해 주세요.")
        result = enrich_player_status(
            run_player_command(player.set_muted, request.muted), db
        )
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="player.mute",
            payload={"muted": request.muted},
        )
    )
    db.commit()
    return result
