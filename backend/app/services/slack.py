"""Slack messages for newly submitted song requests."""

import json
import logging
import os
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)


def send_slack_message(method: str, payload: dict) -> None:
    token = os.getenv("SLACK_BOT_TOKEN")
    if not token:
        return
    request = Request(
        f"https://slack.com/api/{method}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            if not json.load(response).get("ok"):
                logger.warning("Slack rejected %s", method)
    except (OSError, ValueError):
        logger.warning("Slack request failed: %s", method)


def approval_button(label: str, action_value: str) -> dict:
    """A button that approves the request, or fetches its audio if it is already approved."""
    return {
        "type": "actions",
        "elements": [{
            "type": "button",
            "text": {"type": "plain_text", "text": label},
            "action_id": "approve_song_request",
            "value": action_value,
            "style": "primary",
        }],
    }


def notify_song_request(
    action_value: str, title: str, requester_name: str, *, needs_download: bool = False
) -> None:
    channel = os.getenv("SLACK_CHANNEL_ID")
    if not channel:
        return
    blocks = [{
        "type": "section",
        "text": {
            "type": "plain_text",
            "text": f"새 신청곡 · {title[:300]}\n신청한 사람: {requester_name}",
        },
    }]
    if all(os.getenv(key) for key in ("SLACK_SIGNING_SECRET", "SLACK_TEAM_ID", "SLACK_APPROVER_USER_ID", "SLACK_APPROVER_ADMIN_ID")):
        blocks.append(
            approval_button("승인 및 다운로드" if needs_download else "승인", action_value)
        )
    send_slack_message("chat.postMessage", {
        "channel": channel,
        "text": "주크박스 새 신청곡",
        "blocks": blocks,
    })
