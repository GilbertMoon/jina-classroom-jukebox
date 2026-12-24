"""학생이 신청할 노래를 사이트 안에서 찾을 때 쓰는 YouTube 검색 (음원은 받지 않음)."""

import time
from functools import lru_cache
from threading import BoundedSemaphore

from backend.app.config import is_ytdlp_enabled
from backend.app.youtube import VIDEO_ID_PATTERN

RESULT_LIMIT = 10
CACHE_SECONDS = 6 * 60 * 60
# 여러 명이 한꺼번에 검색하면 잠깐 기다렸다가 차례로 처리함
WAIT_SECONDS = 5
_slots = BoundedSemaphore(4)


class SearchUnavailable(Exception):
    pass


def _fetch_entries(query: str) -> list[dict]:
    # 처음 검색할 때만 읽어서 서버가 켜지는 시간을 늘리지 않음
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import YoutubeDLError

    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": 6,
        "retries": 0,
        "extractor_retries": 0,
        "cachedir": False,
        # 검색 전에 YouTube 첫 화면(약 900KB)을 받는 단계를 건너뜀
        "extractor_args": {"youtubetab": {"skip": ["webpage"]}},
    }
    try:
        with YoutubeDL(options) as client:
            info = client.extract_info(f"ytsearch{RESULT_LIMIT}:{query}", download=False)
    except (YoutubeDLError, OSError, ValueError) as exc:
        raise SearchUnavailable from exc
    return [entry for entry in (info or {}).get("entries") or [] if isinstance(entry, dict)]


def _to_item(entry: dict) -> dict | None:
    video_id = entry.get("id")
    title = entry.get("title")
    if not isinstance(video_id, str) or not VIDEO_ID_PATTERN.fullmatch(video_id):
        return None
    if not isinstance(title, str) or not title.strip():
        return None
    if entry.get("live_status") in {"is_live", "is_upcoming"}:
        return None
    channel = entry.get("channel") or entry.get("uploader") or ""
    duration = entry.get("duration")
    return {
        "video_id": video_id,
        "title": title.strip()[:300],
        "channel": str(channel).strip()[:300],
        "duration_seconds": int(duration) if isinstance(duration, (int, float)) else None,
    }


@lru_cache(maxsize=256)
def _cached_search(query: str, _period: int) -> tuple[dict, ...]:
    if not _slots.acquire(timeout=WAIT_SECONDS):
        raise SearchUnavailable
    try:
        items = (_to_item(entry) for entry in _fetch_entries(query))
        return tuple(item for item in items if item)
    finally:
        _slots.release()


def search_videos(query: str) -> list[dict]:
    """Return public YouTube videos for a query; the same query is reused for a few hours."""
    if not is_ytdlp_enabled():
        raise SearchUnavailable
    normalized = " ".join(query.split()).casefold()
    if not normalized:
        return []
    return list(_cached_search(normalized, int(time.time() // CACHE_SECONDS)))
