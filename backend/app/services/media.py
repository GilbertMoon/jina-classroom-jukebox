from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import subprocess
from typing import Protocol
from uuid import UUID

from mutagen import MutagenError
from mutagen.flac import FLAC
from mutagen.id3 import TXXX
from mutagen.mp3 import MP3
from mutagen.oggvorbis import OggVorbis


class MediaValidationError(ValueError):
    pass


class MediaAnalyzerUnavailable(RuntimeError):
    pass


def media_filename(track_id: UUID, extension: str) -> str:
    return f"{track_id}{extension}"


def tag_replay_gain(path: Path, audio, extension: str) -> float:
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise MediaAnalyzerUnavailable("음량 측정에 필요한 FFmpeg가 설치되어 있지 않습니다.")
    try:
        result = subprocess.run(
            [executable, "-nostdin", "-hide_banner", "-i", str(path),
             "-map", "0:a:0", "-af", "replaygain", "-f", "null", "-"],
            capture_output=True, text=True, errors="replace", timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaAnalyzerUnavailable("음량 측정을 완료할 수 없습니다.") from exc
    gain = re.search(r"track_gain\s*=\s*([+-]?\d+\.\d+)\s*dB", result.stderr)
    peak = re.search(r"track_peak\s*=\s*(\d+\.\d+)", result.stderr)
    if result.returncode or not gain or not peak:
        raise MediaValidationError("음원의 체감 음량을 측정할 수 없습니다.")

    values = {"REPLAYGAIN_TRACK_GAIN": f"{gain[1]} dB", "REPLAYGAIN_TRACK_PEAK": peak[1]}
    if audio.tags is None:
        audio.add_tags()
    for key, value in values.items():
        if extension == ".mp3":
            for tag in audio.tags.getall("TXXX"):
                if tag.desc.casefold() == key.casefold():
                    audio.tags.delall(tag.HashKey)
            audio.tags.add(TXXX(encoding=3, desc=key, text=[value]))
        else:
            audio[key] = [value]
    audio.save()
    return float(gain[1])


@dataclass(frozen=True)
class MediaInspection:
    duration_seconds: int
    gain_db: float | None = None


class SourceProvider(Protocol):
    def inspect(self, path: Path, extension: str) -> MediaInspection: ...


class ManualUploadProvider:
    """Validate a locally uploaded audio file without downloading anything."""

    audio_types = {
        ".mp3": MP3,
        ".ogg": OggVorbis,
        ".flac": FLAC,
    }

    def inspect(self, path: Path, extension: str) -> MediaInspection:
        audio_type = self.audio_types.get(extension)
        if audio_type is None:
            raise MediaValidationError("MP3, OGG 또는 FLAC 파일만 등록할 수 있습니다.")
        try:
            audio = audio_type(path)
            duration = round(audio.info.length)
        except (MutagenError, OSError, ValueError) as exc:
            raise MediaValidationError(
                "파일이 손상되었거나 선택한 형식의 재생 가능한 음원이 아닙니다."
            ) from exc
        if duration <= 0:
            raise MediaValidationError("재생 시간이 없는 음원은 등록할 수 없습니다.")
        try:
            gain_db = tag_replay_gain(path, audio, extension)
        except (MutagenError, OSError) as exc:
            raise MediaAnalyzerUnavailable("음량 정보를 저장할 수 없습니다.") from exc
        return MediaInspection(duration_seconds=duration, gain_db=gain_db)


manual_upload_provider = ManualUploadProvider()
