from datetime import datetime
import hashlib
import hmac
import json
import logging
import os
import time
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.app.api.song_requests import ReviewDecision, ReviewSongRequest, apply_song_review
from backend.app.database import SessionLocal
from backend.app.models import SongRequest, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole
from backend.app.services.slack import send_slack_message

router = APIRouter(prefix="/api/slack", tags=["Slack"])
logger = logging.getLogger(__name__)


def approval_message(song: SongRequest, status: str) -> str:
    return (
        f"{song.track.title[:300]}\n신청한 사람: {song.requester.name}\n승인 완료 · {status}"
    )


def approval_result(song: SongRequest) -> str:
    track = song.track
    if track.media_status == MediaStatus.READY:
        status = "음원 준비 완료"
    elif track.media_status == MediaStatus.PROCESSING:
        status = "음원 다운로드 중"
    elif track.media_error or track.media_status == MediaStatus.FAILED:
        status = "음원 다운로드 실패 · 관리자 페이지에서 확인해 주세요."
    else:
        status = "음원 등록 대기 중"
    return approval_message(song, status)


async def approve_in_background(
    request_id: UUID, requested_at: datetime, admin_id: UUID, channel: str, message_ts: str,
) -> None:
    with SessionLocal() as db:
        admin = db.get(User, admin_id)
        if admin is None or not admin.is_active or admin.role != UserRole.ADMIN:
            logger.warning("Slack approver is not an active jukebox administrator")
            return
        tasks = BackgroundTasks()
        try:
            review = await apply_song_review(
                request_id, ReviewSongRequest(decision=ReviewDecision.APPROVE),
                admin, db, tasks, expected_created_at=requested_at,
            )
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            db.rollback()
        else:
            if review.media_status == MediaStatus.PROCESSING and tasks.tasks:
                await update_approval_message(
                    channel,
                    message_ts,
                    approval_message(db.get(SongRequest, request_id), "음원 다운로드 중"),
                )

        # Re-read after the normal web review tasks, including on duplicate clicks.
        await tasks()
        db.expire_all()
        song_request = db.get(SongRequest, request_id)
        if (
            song_request is not None
            and song_request.created_at == requested_at
            and song_request.status == RequestStatus.APPROVED
        ):
            result = approval_result(song_request)
        else:
            result = "이미 처리됐거나 더 이상 승인 대기 중인 신청곡이 아니에요."

    await update_approval_message(channel, message_ts, result)


async def update_approval_message(channel: str, message_ts: str, result: str) -> None:
    await run_in_threadpool(send_slack_message, "chat.update", {
        "channel": channel,
        "ts": message_ts,
        "text": result,
        "mrkdwn": False,
        "blocks": [{"type": "section", "text": {"type": "plain_text", "text": result}}],
    })


@router.post("/actions", include_in_schema=False)
async def slack_actions(request: Request, tasks: BackgroundTasks) -> Response:
    secret = os.getenv("SLACK_SIGNING_SECRET")
    team = os.getenv("SLACK_TEAM_ID")
    channel = os.getenv("SLACK_CHANNEL_ID")
    approver = os.getenv("SLACK_APPROVER_USER_ID")
    admin_id = os.getenv("SLACK_APPROVER_ADMIN_ID")
    if not all((secret, team, channel, approver, admin_id)):
        raise HTTPException(404)

    timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
    if not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 12:
        raise HTTPException(401)
    if abs(time.time() - int(timestamp)) > 300:
        raise HTTPException(401)

    body = await request.body()
    expected = b"v0=" + hmac.new(
        secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256,
    ).hexdigest().encode()
    signature = request.headers.get("X-Slack-Signature", "").encode()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(401)

    try:
        payload = json.loads(parse_qs(body.decode())["payload"][0])
        action, = payload["actions"]
        message_ts = payload["message"]["ts"]
        request_id, created_at = action["value"].split("|", 1)
        request_id = UUID(request_id)
        created_at = datetime.fromisoformat(created_at)
        admin_id = UUID(admin_id)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400) from exc

    def matches_id(field: str, expected_id: str) -> bool:
        item = payload.get(field)
        return isinstance(item, dict) and item.get("id") == expected_id

    checks = {
        "type": payload.get("type") == "block_actions",
        "team": matches_id("team", team),
        "channel": matches_id("channel", channel),
        "approver": matches_id("user", approver),
        "action": action.get("action_id") == "approve_song_request",
        "message_ts": isinstance(message_ts, str) and bool(message_ts),
    }
    failed = [name for name, valid in checks.items() if not valid]
    if failed:
        # Never log Slack payloads, response URLs, identifiers or signatures.
        logger.warning("Slack approval rejected: mismatch=%s", ",".join(failed))
        raise HTTPException(403)

    tasks.add_task(approve_in_background, request_id, created_at, admin_id, channel, message_ts)
    return Response()
