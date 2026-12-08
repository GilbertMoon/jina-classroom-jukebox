from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth_dependencies import (
    AdminUser,
    AdminUserWithCsrf,
    CurrentUser,
    DatabaseSession,
)
from backend.app.database import get_db
from backend.app.models import ControlAuditLog, PlaybackEvent
from backend.app.services.emergency import (
    is_emergency_stopped, playback_lock, set_emergency_stopped,
)
from backend.app.services.player import PlayerError, player
from backend.app.services.scheduler import job_scheduler


router = APIRouter(prefix="/api/player", tags=["player"])

# Player backends use blocking sockets (MPD timeout up to MPD_TIMEOUT_SECONDS).
# These handlers are plain functions so FastAPI runs them in its thread pool and an
# unresponsive MPD cannot stall the event loop that serves every other request.


def run_player_command(command, *args):
    try:
        return command(*args)
    except PlayerError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="오디오 재생 서버에 연결할 수 없습니다.",
        ) from exc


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
    with playback_lock:
        set_emergency_stopped(db, request.enabled)
        db.add(ControlAuditLog(
            admin_id=user.id,
            action="player.emergency_stop" if request.enabled else "player.emergency_release",
        ))
        db.commit()
        if request.enabled:
            try:
                player.stop()
            except PlayerError as exc:
                db.add(ControlAuditLog(admin_id=user.id, action="player.emergency_failed"))
                db.commit()
                raise HTTPException(503, "재생 차단은 켜졌지만 장비 정지를 확인할 수 없습니다.") from exc
    return {"emergency_stopped": request.enabled}


@router.get("/status")
def read_status(user: CurrentUser):
    return run_player_command(player.status)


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
        result = run_player_command(actions[request.action])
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
        result = run_player_command(player.set_volume, request.volume)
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
        result = run_player_command(player.set_muted, request.muted)
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="player.mute",
            payload={"muted": request.muted},
        )
    )
    db.commit()
    return result
