import json
import re
import subprocess
import sys
from functools import lru_cache
from threading import BoundedSemaphore
from urllib.parse import urlencode
from urllib.request import urlopen

from backend.app.config import is_ytdlp_enabled
from backend.app.youtube import canonical_youtube_url

_slots = BoundedSemaphore(3)


class MetadataUnavailable(Exception):
    pass


def _text(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(v.strip() for v in value if isinstance(v, str) and v.strip())
    return value.strip() if isinstance(value, str) else ""


def _song_fields(info: dict) -> tuple[str, str]:
    track = _text(info.get("track"))
    artist = _text(info.get("artists")) or _text(info.get("artist"))
    title = _text(info.get("title"))
    channel = _text(info.get("channel")) or _text(info.get("author_name"))
    channel = re.sub(r" - Topic$", "", channel, flags=re.I)
    # Only split a conventional artist – title line when it agrees with known fields.
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if len(parts) == 2 and (not artist or parts[0].casefold() == artist.casefold()):
        if not track or parts[1].casefold().startswith(track.casefold()):
            artist = artist or parts[0]
            title = parts[1]
    if not track:
        title = re.sub(
            r"\s*[\[(](?:official\s+)?(?:music video|video|audio|lyric video|lyrics|m/v|mv)[\])]\s*$",
            "", title, flags=re.I,
        ).strip() or title
    return (track or title)[:300], (artist or channel)[:300]


def _extract(url: str) -> dict:
    result = subprocess.run(
        [
            sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
            "--skip-download", "--ignore-no-formats-error", "--no-warnings",
            "--socket-timeout", "4", "--retries", "0", "--extractor-retries", "0",
            "--print", "%(.{track,artists,artist,title,channel})j", url,
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=10, check=True,
    )
    return json.loads(result.stdout)


@lru_cache(maxsize=256)
def lookup_song(video_id: str) -> tuple[str, str]:
    """Read public metadata for a validated ID, without fetching media files."""
    if not _slots.acquire(blocking=False):
        raise MetadataUnavailable
    try:
        url = canonical_youtube_url(video_id)
        if is_ytdlp_enabled():
            try:
                info = _extract(url)
                if isinstance(info, dict):
                    title, artist = _song_fields(info)
                    if title:
                        return title, artist
            except (subprocess.SubprocessError, OSError, ValueError):
                pass
        query = urlencode({"url": url, "format": "json"})
        try:
            with urlopen("https://www.youtube.com/oembed?" + query, timeout=4) as response:
                info = json.loads(response.read(65536))
            if isinstance(info, dict):
                title, artist = _song_fields(info)
                if title:
                    return title, artist
        except (OSError, ValueError) as exc:
            raise MetadataUnavailable from exc
        raise MetadataUnavailable
    finally:
        _slots.release()
