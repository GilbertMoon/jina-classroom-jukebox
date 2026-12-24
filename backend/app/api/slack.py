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
from backend.app.models.entities import RequestStatus, UserRole
from backend.app.services.slack import send_slack_message

router = APIRouter(prefix="/api/slack", tags=["Slack"])
logger = logging.getLogger(__name__)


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
            await apply_song_review(
                request_id, ReviewSongRequest(decision=ReviewDecision.APPROVE),
                admin, db, tasks, expected_created_at=requested_at,
            )
            result = "주크박스에서 신청곡을 승인했어요."
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            song_request = db.get(SongRequest, request_id)
            if (
                song_request is not None
                and song_request.created_at == requested_at
                and song_request.status == RequestStatus.APPROVED
            ):
                result = "주크박스에서 신청곡을 승인했어요."
            else:
                result = "이미 처리됐거나 더 이상 승인 대기 중인 신청곡이 아니에요."

        # Slack already acknowledged the click. Finish the same post-review
        # tasks as the web handler before closing this database session.
        await tasks()

    await run_in_threadpool(send_slack_message, "chat.update", {
        "channel": channel,
        "ts": message_ts,
        "text": result,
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

    if (
        payload.get("type") != "block_actions"
        or payload.get("team", {}).get("id") != team
        or payload.get("channel", {}).get("id") != channel
        or payload.get("user", {}).get("id") != approver
        or action.get("action_id") != "approve_song_request"
        or not isinstance(message_ts, str)
    ):
        raise HTTPException(403)

    tasks.add_task(approve_in_background, request_id, created_at, admin_id, channel, message_ts)
    return Response()
