from dataclasses import dataclass
import importlib.util
import json
import logging
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Protocol
from uuid import UUID

from mutagen import MutagenError
from mutagen.flac import FLAC
from mutagen.id3 import TXXX
from mutagen.mp3 import MP3
from mutagen.oggvorbis import OggVorbis
from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.app.config import get_loudnorm_targets
from backend.app.models.entities import MediaStatus, Track
from backend.app.youtube import canonical_youtube_url, extract_youtube_video_id


logger = logging.getLogger(__name__)


class MediaValidationError(ValueError):
    pass


class MediaAnalyzerUnavailable(RuntimeError):
    pass


class MediaProcessingError(RuntimeError):
    pass


STALE_TEMP_PREFIXES = (".upload-", ".norm-", ".ytdlp-", ".ytdlp-out-")


def media_filename(track_id: UUID, extension: str) -> str:
    return f"{track_id}{extension}"


def cleanup_stale_temp_files(media_root: Path) -> int:
    """Remove leftover hidden temporary files/directories in media_root."""
    if not media_root.is_dir():
        return 0
    removed = 0
    for entry in media_root.iterdir():
        if not entry.name.startswith(STALE_TEMP_PREFIXES):
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def recover_stale_processing_tracks(db: Session) -> int:
    """Reset tracks left in PROCESSING with no saved file after an abrupt shutdown."""
    result = db.execute(
        update(Track)
        .where(
            Track.media_status == MediaStatus.PROCESSING,
            Track.media_path.is_(None),
        )
        .values(
            media_status=MediaStatus.PENDING_ACQUISITION,
            media_error="서버가 다시 시작되면서 음원 받기가 멈췄어요. 다시 받아 주세요.",
        )
    )
    db.commit()
    return result.rowcount or 0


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


class AudioLoudnessNormalizer:
    """Normalize audio tracks to a consistent EBU R128 loudness using ffmpeg."""

    codec_args = {
        ".mp3": ["-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100"],
        ".ogg": ["-c:a", "libvorbis", "-q:a", "5", "-ar", "44100"],
        ".flac": ["-c:a", "flac", "-ar", "44100"],
    }

    _json_pattern = re.compile(r'\{[^{}]*"input_i"[^{}]*\}', re.DOTALL)
    _required_keys = (
        "input_i",
        "input_tp",
        "input_lra",
        "input_thresh",
        "target_offset",
    )

    @classmethod
    def parse_measurements(cls, stderr_text: str) -> dict[str, str] | None:
        matches = cls._json_pattern.findall(stderr_text)
        if not matches:
            return None
        try:
            parsed = json.loads(matches[-1])
        except json.JSONDecodeError:
            return None
        measurements: dict[str, str] = {}
        for key in cls._required_keys:
            raw = parsed.get(key)
            if raw is None:
                return None
            try:
                numeric = float(raw)
            except (TypeError, ValueError):
                return None
            if not math.isfinite(numeric):
                return None
            measurements[key] = f"{numeric:.2f}"
        return measurements

    def _find_ffmpeg(self) -> str:
        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise MediaProcessingError(
                "ffmpeg가 설치되어 있지 않습니다. WSL/Ubuntu에서 'sudo apt install -y ffmpeg'를 실행해 주세요."
            )
        return ffmpeg_path

    def normalize(
        self,
        input_path: Path,
        output_path: Path,
        extension: str,
        *,
        apply_loudnorm: bool = True,
        title: str | None = None,
        artist: str | None = None,
        timeout_seconds: int = 180,
    ) -> None:
        codec = self.codec_args.get(extension)
        if codec is None:
            raise MediaValidationError("MP3, OGG 또는 FLAC 파일만 처리할 수 있습니다.")
        ffmpeg = self._find_ffmpeg()
        target_i, target_tp, target_lra = get_loudnorm_targets()

        filter_args: list[str] = []
        if apply_loudnorm:
            measure_cmd = [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-nostats",
                "-i",
                str(input_path),
                "-vn",
                "-af",
                f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
                "-f",
                "null",
                "-",
            ]
            measure = self._run(measure_cmd, timeout_seconds, "음량 분석")
            measured = self.parse_measurements(measure.stderr)
            if measured is not None:
                loudnorm_filter = (
                    f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
                    f":measured_I={measured['input_i']}"
                    f":measured_TP={measured['input_tp']}"
                    f":measured_LRA={measured['input_lra']}"
                    f":measured_thresh={measured['input_thresh']}"
                    f":offset={measured['target_offset']}"
                    f":linear=true"
                )
            else:
                loudnorm_filter = (
                    f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
                )
            filter_args = ["-af", loudnorm_filter]

        metadata_args: list[str] = []
        if title:
            metadata_args.extend(["-metadata", f"title={title}"])
        if artist:
            metadata_args.extend(["-metadata", f"artist={artist}"])

        encode_cmd = [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(input_path),
            "-vn",
            *filter_args,
            *codec,
            *metadata_args,
            str(output_path),
        ]
        try:
            self._run(encode_cmd, timeout_seconds, "음원 변환 및 Loudness 정규화")
        except Exception:
            output_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _run(
        command: list[str], timeout_seconds: int, action_label: str
    ) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise MediaProcessingError(
                f"{action_label} 시간이 초과되었습니다."
            ) from exc
        except OSError as exc:
            raise MediaProcessingError(
                f"{action_label} 실행 중 오류가 발생했습니다."
            ) from exc
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            reason = detail[-1] if detail else f"exit {result.returncode}"
            raise MediaProcessingError(f"{action_label}에 실패했습니다: {reason}")
        return result


# yt-dlp 는 영어로만 알려 주므로, 자주 나오는 실패는 관리자가 바로 알아볼 말로 바꿈
YTDLP_FAILURES = (
    (("private video", "video is private"), "비공개 영상이라 받을 수 없어요."),
    (("confirm your age", "age-restricted"), "나이 확인이 필요한 영상이라 받을 수 없어요."),
    (("not a bot", "http error 429"), "YouTube가 음원 받기를 잠시 막았어요. 조금 뒤에 다시 받아 주세요."),
    (("in your country",), "우리나라에서는 볼 수 없는 영상이에요."),
    (("live event will begin", "premieres in"), "아직 시작하지 않은 영상이에요."),
    (("video unavailable", "has been removed"), "삭제되었거나 볼 수 없는 영상이에요."),
    (("http error 403",), "YouTube가 음원 받기를 거절했어요. 조금 뒤에 다시 받아 주세요."),
    (
        ("name resolution", "failed to resolve", "timed out", "connection re", "network is unreachable"),
        "YouTube에 연결하지 못했어요. 서버의 인터넷 연결을 확인해 주세요.",
    ),
)


def explain_ytdlp_failure(reason: str) -> str:
    lowered = reason.lower()
    for clues, explanation in YTDLP_FAILURES:
        if any(clue in lowered for clue in clues):
            return explanation
    return f"yt-dlp 다운로드에 실패했습니다: {reason}"


class YtDlpAcquisitionProvider:
    """Download an approved YouTube audio track via yt-dlp and normalize loudness."""

    def __init__(self, normalizer: AudioLoudnessNormalizer) -> None:
        self.normalizer = normalizer

    @staticmethod
    def _ytdlp_command() -> list[str]:
        binary = shutil.which("yt-dlp")
        if binary:
            return [binary]
        if importlib.util.find_spec("yt_dlp") is not None:
            return [sys.executable, "-m", "yt_dlp"]
        raise MediaProcessingError(
            "yt-dlp가 설치되어 있지 않습니다. 가상환경에서 'pip install yt-dlp'를 실행해 주세요."
        )

    def download_source(
        self,
        youtube_url: str,
        destination_dir: Path,
        *,
        max_size_mb: int = 50,
        timeout_seconds: int = 180,
    ) -> Path:
        video_id = extract_youtube_video_id(youtube_url)
        if video_id is None:
            raise MediaValidationError("올바른 YouTube 영상 주소가 아닙니다.")
        canonical_url = canonical_youtube_url(video_id)
        ytdlp_cmd = self._ytdlp_command()

        destination_dir.mkdir(parents=True, exist_ok=True)
        command = [
            *ytdlp_cmd,
            "--no-playlist",
            "--no-warnings",
            "--restrict-filenames",
            "--max-filesize",
            f"{max(1, max_size_mb)}M",
            "-f",
            "bestaudio/best",
            "-o",
            str(destination_dir / "source.%(ext)s"),
            canonical_url,
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise MediaProcessingError(
                "yt-dlp 다운로드 시간이 초과되었습니다."
            ) from exc
        except OSError as exc:
            raise MediaProcessingError(
                "yt-dlp 실행 중 오류가 발생했습니다."
            ) from exc

        if result.returncode != 0:
            lines = [
                line.strip()
                for line in (result.stderr or result.stdout or "").splitlines()
                if line.strip()
            ]
            reason = lines[-1] if lines else f"exit {result.returncode}"
            logger.warning("yt-dlp failed for %s: %s", video_id, reason)
            raise MediaProcessingError(explain_ytdlp_failure(reason))

        candidates = sorted(
            path
            for path in destination_dir.iterdir()
            if path.is_file()
            and not path.name.endswith((".part", ".ytdl", ".temp"))
        )
        if not candidates:
            raise MediaProcessingError(
                "yt-dlp가 파일 크기 제한을 초과했거나 오디오 파일을 내려받지 못했습니다."
            )
        return candidates[0]

    def download_to_mp3(
        self,
        youtube_url: str,
        output_path: Path,
        *,
        apply_loudnorm: bool = True,
        title: str | None = None,
        artist: str | None = None,
        max_size_mb: int = 50,
        timeout_seconds: int = 180,
    ) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".ytdlp-", dir=output_path.parent
        ) as temp_dir_name:
            source_path = self.download_source(
                youtube_url,
                Path(temp_dir_name),
                max_size_mb=max_size_mb,
                timeout_seconds=timeout_seconds,
            )
            self.normalizer.normalize(
                source_path,
                output_path,
                ".mp3",
                apply_loudnorm=apply_loudnorm,
                title=title,
                artist=artist,
                timeout_seconds=timeout_seconds,
            )


manual_upload_provider = ManualUploadProvider()
audio_loudness_normalizer = AudioLoudnessNormalizer()
ytdlp_acquisition_provider = YtDlpAcquisitionProvider(audio_loudness_normalizer)
