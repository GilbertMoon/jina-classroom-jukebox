from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.app.auth_dependencies import (
    AdminUserWithCsrf,
    CurrentUser,
)
from backend.app.database import get_db
from backend.app.models import ControlAuditLog, Playlist, PlaylistItem, Track as TrackModel
from backend.app.services.player import (
    PlayerConfigurationError,
    PlayerError,
    Track as PlayerTrack,
    player,
)


router = APIRouter(prefix="/api/player", tags=["player"])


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


@router.get("/status")
async def read_status(user: CurrentUser, db: Session = Depends(get_db)):
    return enrich_player_status(run_player_command(player.status), db)


@router.get("/health")
async def player_health(user: CurrentUser):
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
async def control_player(
    request: ControlRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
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

    actions = {
        PlayerAction.PLAY: player.play,
        PlayerAction.PAUSE: player.pause,
        PlayerAction.STOP: player.stop,
        PlayerAction.NEXT: player.next,
    }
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
async def update_volume(
    request: VolumeRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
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
async def update_mute(
    request: MuteRequest,
    user: AdminUserWithCsrf,
    db: Session = Depends(get_db),
):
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
