import asyncio
import hashlib
import logging
import os
from pathlib import Path
import tempfile
from threading import Lock
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from backend.app.auth_dependencies import AdminUser, AdminUserWithCsrf, DatabaseSession, UserWithCsrf
from backend.app.config import (
    get_max_media_size_bytes,
    get_media_root,
    get_ytdlp_timeout_seconds,
    is_loudnorm_enabled,
    is_loudnorm_on_upload_enabled,
    is_ytdlp_enabled,
)
from backend.app.models import ControlAuditLog, SongRequest, Track
from backend.app.models.entities import MediaStatus, RequestStatus, utc_now
from backend.app.services.auto_playlist import append_to_auto_playlist, place_ready_track
from backend.app.services.emergency import playback_lock
from backend.app.services.media import (
    MediaAnalyzerUnavailable,
    MediaProcessingError,
    MediaValidationError,
    audio_loudness_normalizer,
    manual_upload_provider,
    media_filename,
    ytdlp_acquisition_provider,
)
from backend.app.services.youtube_metadata import MetadataUnavailable, lookup_song
from backend.app.services.youtube_search import SearchUnavailable, search_videos
from backend.app.youtube import canonical_youtube_url, extract_youtube_video_id


router = APIRouter(prefix="/api/media", tags=["media"])
ALLOWED_EXTENSIONS = {".mp3", ".ogg", ".flac"}
CHUNK_SIZE = 1024 * 1024
DUPLICATE_MEDIA_DETAIL = "같은 음원 파일이 다른 곡에 이미 등록되어 있습니다."
UNKNOWN_DOWNLOAD_ERROR = "알 수 없는 문제로 음원을 받지 못했어요."
media_commit_lock = Lock()
# 여러 곡을 연달아 승인해도 서버가 느려지지 않게 두 곡씩만 받음
approval_downloads = asyncio.Semaphore(2)
logger = logging.getLogger(__name__)


class MediaUploadResponse(BaseModel):
    track_id: UUID
    status: MediaStatus
    original_filename: str
    size_bytes: int
    duration_seconds: int
    source_sha256: str
    sha256: str
    loudnorm_applied: bool = False
    playlist_name: str | None = None
    in_request_line: bool = False


class MetadataRequest(BaseModel):
    youtube_url: str = Field(min_length=1, max_length=2048)


@router.post("/youtube-metadata")
def youtube_metadata(payload: MetadataRequest, user: UserWithCsrf):
    video_id = extract_youtube_video_id(payload.youtube_url)
    if not video_id:
        raise HTTPException(422, "올바른 YouTube 영상 주소를 입력해 주세요.")
    try:
        title, artist = lookup_song(video_id)
    except MetadataUnavailable as exc:
        raise HTTPException(503, "곡 정보를 찾지 못했습니다. 직접 입력해 주세요.") from exc
    return {"title": title, "artist_or_channel": artist or None}


class YoutubeSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=100)


@router.post("/youtube-search")
def youtube_search(payload: YoutubeSearchRequest, user: UserWithCsrf):
    try:
        return {"items": search_videos(payload.query)}
    except SearchUnavailable as exc:
        raise HTTPException(503, "지금은 검색할 수 없어요. 잠시 뒤 다시 해 주세요.") from exc


class YtDlpDownloadRequest(BaseModel):
    track_id: UUID
    rights_confirmed: bool = True
    rights_note: str | None = Field(default=None, max_length=500)
    apply_loudnorm: bool = True


class DirectYtDlpDownloadRequest(BaseModel):
    youtube_url: str = Field(min_length=1, max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    artist_or_channel: str | None = Field(default=None, max_length=300)
    rights_confirmed: bool = True
    rights_note: str | None = Field(default=None, max_length=500)
    apply_loudnorm: bool = True


class MediaLibraryItem(BaseModel):
    track_id: UUID
    media_filename: str | None
    title: str
    artist_or_channel: str | None
    status: MediaStatus
    original_filename: str | None
    content_type: str | None
    size_bytes: int | None
    duration_seconds: int | None
    rights_status: str | None
    rights_note: str | None


@router.get("", response_model=list[MediaLibraryItem])
async def list_media_library(user: AdminUser, db: DatabaseSession):
    """Return every track that has entered the local-media workflow."""
    tracks = db.scalars(
        select(Track)
        .where(Track.media_status != MediaStatus.NOT_AVAILABLE)
        .order_by(Track.created_at.desc(), Track.id)
    ).all()
    return [
        MediaLibraryItem(
            track_id=track.id,
            media_filename=Path(track.media_path).name if track.media_path else None,
            title=track.title,
            artist_or_channel=track.artist_or_channel,
            status=track.media_status,
            original_filename=track.media_original_filename,
            content_type=track.media_content_type,
            size_bytes=track.media_size_bytes,
            duration_seconds=track.duration_seconds,
            rights_status=track.rights_status,
            rights_note=track.rights_note,
        )
        for track in tracks
    ]


@router.post("/{track_id}/restore", status_code=status.HTTP_204_NO_CONTENT)
def restore_deleted_song(track_id: UUID, user: AdminUserWithCsrf, db: DatabaseSession):
    """Make a deleted song playable again. Its audio file was never removed."""
    track = db.get(Track, track_id, with_for_update=True)
    if track is None:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    if track.media_status != MediaStatus.BLOCKED:
        raise HTTPException(status_code=409, detail="삭제한 곡만 되살릴 수 있습니다.")
    track.media_status = MediaStatus.READY
    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action="media.restore",
            payload={"track_id": str(track.id), "title": track.title},
        )
    )
    db.commit()


class ReinstatedSong(BaseModel):
    media_status: MediaStatus
    restored_requests: int
    playlist_name: str | None = None
    in_request_line: bool = False


@router.post("/{track_id}/reinstate")
def reinstate_song(track_id: UUID, user: AdminUserWithCsrf, db: DatabaseSession) -> ReinstatedSong:
    """Restore removed songs without approving a new submission or a manual rejection."""
    with playback_lock:
        track = db.get(Track, track_id, with_for_update=True, populate_existing=True)
        if track is None:
            raise HTTPException(404, "곡을 찾을 수 없습니다.")
        requests = db.scalars(
            select(SongRequest).where(SongRequest.track_id == track_id).with_for_update()
        ).all()
        if any(item.status == RequestStatus.PENDING for item in requests):
            raise HTTPException(409, "새 신청이 있어요. 신청곡 승인에서 검토해 주세요.")
        if any(item.status == RequestStatus.APPROVED for item in requests):
            raise HTTPException(409, "이미 승인된 신청곡입니다.")
        removed = [
            item for item in requests
            if item.status == RequestStatus.REJECTED and item.reviewed_by is None
        ]
        if not removed and track.media_status != MediaStatus.BLOCKED:
            raise HTTPException(409, "이미 복구했거나 목록에서 빠진 곡이 아닙니다.")
        if track.media_status == MediaStatus.PROCESSING:
            raise HTTPException(409, "음원 처리 중입니다. 잠시 뒤 다시 시도해 주세요.")
        if not track.media_path and not removed:
            raise HTTPException(409, "복구할 음원이 없습니다.")

        reviewed_at = utc_now()
        for item in removed:
            item.status = RequestStatus.APPROVED
            item.reviewed_at = reviewed_at
            item.reviewed_by = user.id
            item.reject_reason = None
            item.is_hidden = False
        track.media_status = MediaStatus.READY if track.media_path else MediaStatus.PENDING_ACQUISITION
        if track.media_path:
            track.media_error = None
        db.add(ControlAuditLog(
            admin_id=user.id,
            action="player.song_reinstated",
            payload={"track_id": str(track_id), "request_ids": [str(item.id) for item in removed]},
        ))
        db.commit()

        result = ReinstatedSong(media_status=track.media_status, restored_requests=len(removed))
        if track.media_status == MediaStatus.READY:
            if removed:
                placed = place_ready_track(db, track_id, user.id)
                result.playlist_name = placed.playlist_name
                result.in_request_line = placed.in_request_line
            else:
                # Direct uploads have no student request to put in the priority line.
                result.playlist_name = append_to_auto_playlist(db, track_id, user.id)
        return result


def hash_and_size(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size_bytes = 0
    with path.open("rb") as source:
        while chunk := source.read(CHUNK_SIZE):
            size_bytes += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size_bytes


def safe_original_filename(filename: str | None) -> str:
    cleaned = (filename or "audio").replace("\\", "/").rsplit("/", 1)[-1]
    return cleaned[:255] or "audio"


def validate_rights_input(rights_confirmed: bool, rights_note: str | None) -> str | None:
    if not rights_confirmed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="이용 권한을 확인해야 음원을 등록할 수 있습니다.",
        )
    return (rights_note or "").strip() or None


def ensure_no_duplicate_media(
    db: DatabaseSession, *, track_id: UUID, hashes: set[str]
) -> None:
    candidate_hashes = {value for value in hashes if value}
    if not candidate_hashes:
        return
    duplicate = db.scalar(
        select(Track).where(
            Track.id != track_id,
            or_(
                Track.sha256.in_(candidate_hashes),
                Track.source_sha256.in_(candidate_hashes),
            ),
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=DUPLICATE_MEDIA_DETAIL,
        )


def _acquire_media_hash_locks(db: DatabaseSession, hashes: set[str]) -> None:
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return
    keys = sorted({int(value[:15], 16) for value in hashes if value})
    for key in keys:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _finalize_and_commit_media(
    *,
    db: DatabaseSession,
    track_id: UUID,
    final_candidate: Path,
    final_path: Path,
    source_sha256: str,
    final_sha256: str,
    final_size_bytes: int,
    duration_seconds: int,
    gain_db: float | None,
    original_filename: str,
    content_type: str | None,
    rights_note: str | None,
    should_normalize: bool,
    user: AdminUserWithCsrf,
    audit_action: str,
    include_youtube_video_id: bool = False,
    allow_processing: bool = False,
    song_info: tuple[str, str | None] | None = None,
) -> MediaUploadResponse:
    with media_commit_lock:
        _acquire_media_hash_locks(db, {source_sha256, final_sha256})
        # Re-read under a row lock after processing so another request cannot
        # publish a second file for this track while this transaction commits.
        track = db.scalar(
            select(Track)
            .where(Track.id == track_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if track is None:
            raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
        if track.media_status == MediaStatus.READY or track.media_path:
            raise HTTPException(status_code=409, detail="이미 음원이 등록된 곡입니다.")
        if not allow_processing and track.media_status == MediaStatus.PROCESSING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="이미 음원을 다운로드·처리 중입니다.",
            )

        # 2차 중복 검사 (작업 전 원본 해시 + 작업 후 최종 저장 해시 모두 교차 확인)
        ensure_no_duplicate_media(
            db, track_id=track.id, hashes={source_sha256, final_sha256}
        )

        final_written = False
        committed = False
        try:
            # A setgid media directory gives the MPD group read access.
            if os.name == "posix":
                final_candidate.chmod(0o640)
            os.replace(final_candidate, final_path)
            final_written = True

            if song_info is not None:
                track.title, track.artist_or_channel = song_info
            track.media_path = final_path.name
            track.source_sha256 = source_sha256
            track.sha256 = final_sha256
            track.rights_status = "CONFIRMED"
            track.rights_note = rights_note
            track.media_original_filename = original_filename
            track.media_content_type = content_type
            track.media_size_bytes = final_size_bytes
            track.duration_seconds = duration_seconds
            track.media_status = MediaStatus.READY
            track.media_error = None

            audit_payload: dict[str, object] = {
                "track_id": str(track.id),
                "title": track.title,
                "filename": original_filename,
                "size_bytes": final_size_bytes,
                "source_sha256": source_sha256,
                "sha256": final_sha256,
                "replay_gain_db": gain_db,
                "loudnorm_applied": should_normalize,
            }
            if include_youtube_video_id:
                audit_payload["youtube_video_id"] = track.youtube_video_id

            db.add(
                ControlAuditLog(
                    admin_id=user.id,
                    action=audit_action,
                    payload=audit_payload,
                )
            )
            try:
                db.commit()
                committed = True
            except IntegrityError as exc:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="동시에 등록된 동일 음원이 있어 저장하지 않았습니다.",
                ) from exc
            except SQLAlchemyError:
                db.rollback()
                raise
        finally:
            if final_written and not committed:
                final_path.unlink(missing_ok=True)

        return MediaUploadResponse(
            track_id=track.id,
            status=track.media_status,
            original_filename=original_filename,
            size_bytes=final_size_bytes,
            duration_seconds=duration_seconds,
            source_sha256=source_sha256,
            sha256=final_sha256,
            loudnorm_applied=should_normalize,
        )


async def store_validated_media(
    *,
    track_id: UUID,
    track_title: str,
    track_artist: str | None,
    file: UploadFile,
    rights_note: str | None,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    audit_action: str,
    apply_loudnorm: bool | None = None,
) -> MediaUploadResponse:
    try:
        original_filename = safe_original_filename(file.filename)
        extension = Path(original_filename).suffix.lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="MP3, OGG 또는 FLAC 파일만 등록할 수 있습니다.",
            )

        should_normalize = (
            is_loudnorm_on_upload_enabled()
            if apply_loudnorm is None
            else apply_loudnorm
        ) and is_loudnorm_enabled()

        max_size_bytes = get_max_media_size_bytes()
        media_root = get_media_root()
        media_root.mkdir(parents=True, exist_ok=True)
        final_path = media_root / media_filename(track_id, extension)

        with tempfile.TemporaryDirectory(
            prefix=".upload-", dir=media_root
        ) as temp_dir_name:
            temp_dir = Path(temp_dir_name)
            source_path = temp_dir / f"source{extension}"
            source_size_bytes = 0
            source_digest = hashlib.sha256()

            with source_path.open("wb") as destination:
                while chunk := await file.read(CHUNK_SIZE):
                    source_size_bytes += len(chunk)
                    if source_size_bytes > max_size_bytes:
                        raise HTTPException(
                            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                            detail="파일이 허용된 최대 크기를 초과했습니다.",
                        )
                    source_digest.update(chunk)
                    destination.write(chunk)
            if source_size_bytes == 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="빈 파일은 등록할 수 없습니다.",
                )

            # 1차 중복 검사 (작업 전 업로드 원본 파일 기준)
            source_sha256 = source_digest.hexdigest()
            ensure_no_duplicate_media(
                db, track_id=track_id, hashes={source_sha256}
            )

            try:
                inspection = await run_in_threadpool(
                    manual_upload_provider.inspect, source_path, extension
                )
            except MediaAnalyzerUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except MediaValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=str(exc),
                ) from exc

            final_candidate = source_path
            if should_normalize:
                normalized_path = temp_dir / f"normalized{extension}"
                try:
                    await run_in_threadpool(
                        audio_loudness_normalizer.normalize,
                        source_path,
                        normalized_path,
                        extension,
                        apply_loudnorm=True,
                        title=track_title,
                        artist=track_artist,
                        timeout_seconds=get_ytdlp_timeout_seconds(),
                    )
                except MediaProcessingError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail=str(exc),
                    ) from exc
                source_path.unlink(missing_ok=True)
                if not normalized_path.is_file() or normalized_path.stat().st_size == 0:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail="정규화된 음원 파일이 비어 있습니다.",
                    )
                if normalized_path.stat().st_size > max_size_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="정규화된 파일이 허용된 최대 크기를 초과했습니다.",
                    )
                try:
                    inspection = await run_in_threadpool(
                        manual_upload_provider.inspect,
                        normalized_path,
                        extension,
                    )
                except MediaAnalyzerUnavailable as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
                except MediaValidationError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=str(exc),
                    ) from exc
                final_candidate = normalized_path

            # 작업 후 최종 저장 파일 기준 해시 계산 (loudnorm + ReplayGain 태깅 완료 후)
            final_sha256, final_size_bytes = await run_in_threadpool(
                hash_and_size, final_candidate
            )
            if final_size_bytes == 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="빈 파일은 등록할 수 없습니다.",
                )
            if final_size_bytes > max_size_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="정규화된 파일이 허용된 최대 크기를 초과했습니다."
                    if should_normalize
                    else "파일이 허용된 최대 크기를 초과했습니다.",
                )

            return _finalize_and_commit_media(
                db=db,
                track_id=track_id,
                final_candidate=final_candidate,
                final_path=final_path,
                source_sha256=source_sha256,
                final_sha256=final_sha256,
                final_size_bytes=final_size_bytes,
                duration_seconds=inspection.duration_seconds,
                gain_db=inspection.gain_db,
                original_filename=original_filename,
                content_type=file.content_type,
                rights_note=rights_note,
                should_normalize=should_normalize,
                user=user,
                audit_action=audit_action,
            )
    finally:
        await file.close()


async def acquire_track_via_ytdlp(
    *,
    track: Track,
    youtube_url: str,
    rights_note: str | None,
    apply_loudnorm: bool,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    audit_action: str,
    song_info: tuple[str, str | None] | None = None,
) -> MediaUploadResponse:
    track_id = track.id
    track_title, track_artist = song_info or (track.title, track.artist_or_channel)
    original_filename = f"{track.youtube_video_id or track_id}.mp3"

    should_normalize = apply_loudnorm and is_loudnorm_enabled()
    media_root = get_media_root()
    media_root.mkdir(parents=True, exist_ok=True)
    final_path = media_root / media_filename(track_id, ".mp3")
    max_size_bytes = get_max_media_size_bytes()
    max_size_mb = max(1, max_size_bytes // (1024 * 1024))
    timeout_seconds = get_ytdlp_timeout_seconds()

    with tempfile.TemporaryDirectory(
        prefix=".ytdlp-", dir=media_root
    ) as temp_dir_name:
        temp_dir = Path(temp_dir_name)
        try:
            source_path = await run_in_threadpool(
                ytdlp_acquisition_provider.download_source,
                youtube_url,
                temp_dir,
                max_size_mb=max_size_mb,
                timeout_seconds=timeout_seconds,
            )
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        except MediaProcessingError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

        # 작업 전 해시 계산 (yt-dlp 원본 다운로드 파일 기준)
        source_sha256, source_size_bytes = await run_in_threadpool(
            hash_and_size, source_path
        )
        if source_size_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="다운로드된 음원 파일이 비어 있습니다.",
            )
        if source_size_bytes > max_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="다운로드된 파일이 허용된 최대 크기를 초과했습니다.",
            )

        # 1차 중복 검사 (FFmpeg 변환·정규화 전 원본 파일 기준)
        ensure_no_duplicate_media(
            db, track_id=track_id, hashes={source_sha256}
        )

        output_path = temp_dir / "output.mp3"
        try:
            await run_in_threadpool(
                audio_loudness_normalizer.normalize,
                source_path,
                output_path,
                ".mp3",
                apply_loudnorm=should_normalize,
                title=track_title,
                artist=track_artist,
                timeout_seconds=timeout_seconds,
            )
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc
        except MediaProcessingError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc
        source_path.unlink(missing_ok=True)

        if not output_path.is_file() or output_path.stat().st_size == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="다운로드된 음원 파일이 비어 있습니다.",
            )
        if output_path.stat().st_size > max_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="다운로드된 파일이 허용된 최대 크기를 초과했습니다.",
            )

        try:
            inspection = await run_in_threadpool(
                manual_upload_provider.inspect, output_path, ".mp3"
            )
        except MediaAnalyzerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        # 작업 후 최종 저장 파일 기준 해시 계산 (변환 + loudnorm + ReplayGain 태깅 완료 후)
        final_sha256, final_size_bytes = await run_in_threadpool(
            hash_and_size, output_path
        )
        if final_size_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="다운로드된 음원 파일이 비어 있습니다.",
            )
        if final_size_bytes > max_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="다운로드된 파일이 허용된 최대 크기를 초과했습니다.",
            )

        return _finalize_and_commit_media(
            db=db,
            track_id=track_id,
            final_candidate=output_path,
            final_path=final_path,
            source_sha256=source_sha256,
            final_sha256=final_sha256,
            final_size_bytes=final_size_bytes,
            duration_seconds=inspection.duration_seconds,
            gain_db=inspection.gain_db,
            original_filename=original_filename,
            content_type="audio/mpeg",
            rights_note=rights_note,
            should_normalize=should_normalize,
            user=user,
            audit_action=audit_action,
            include_youtube_video_id=True,
            allow_processing=True,
            song_info=song_info,
        )


async def place_requested_track(
    result: MediaUploadResponse, db: DatabaseSession, admin_id: UUID
) -> MediaUploadResponse:
    placed = await run_in_threadpool(place_ready_track, db, result.track_id, admin_id)
    result.playlist_name = placed.playlist_name
    result.in_request_line = placed.in_request_line
    return result


def claim_for_download(db: DatabaseSession, track_id: UUID) -> bool:
    """Mark a track as downloading. Only one caller can win until it finishes."""
    claimed = db.execute(
        update(Track)
        .where(
            Track.id == track_id,
            Track.media_status.not_in([MediaStatus.PROCESSING, MediaStatus.READY]),
            Track.media_path.is_(None),
            Track.source_url.is_not(None),
        )
        .values(media_status=MediaStatus.PROCESSING, media_error=None)
    )
    db.commit()
    return claimed.rowcount == 1


def release_failed_download(db: DatabaseSession, track_id: UUID, error: Exception) -> None:
    """Put a track back among the songs waiting for audio, with the reason."""
    db.rollback()
    track = db.get(Track, track_id, with_for_update=True, populate_existing=True)
    if track is None or track.media_status != MediaStatus.PROCESSING:
        db.rollback()
        return
    still_wanted = db.scalar(
        select(SongRequest.id)
        .where(
            SongRequest.track_id == track_id,
            SongRequest.status == RequestStatus.APPROVED,
        )
        .limit(1)
    )
    if still_wanted is None:
        # The song was removed while its audio was being fetched.
        track.media_status = MediaStatus.NOT_AVAILABLE
    else:
        track.media_status = MediaStatus.PENDING_ACQUISITION
        reason = error.detail if isinstance(error, HTTPException) else UNKNOWN_DOWNLOAD_ERROR
        track.media_error = str(reason)[:500]
    db.commit()


async def download_requested_track(
    db: DatabaseSession,
    track_id: UUID,
    user: AdminUserWithCsrf,
    *,
    rights_note: str | None = None,
    apply_loudnorm: bool = True,
) -> MediaUploadResponse:
    """Download the audio of a claimed request and place it in the playlist and the line."""
    try:
        track = db.get(Track, track_id, populate_existing=True)
        result = await acquire_track_via_ytdlp(
            track=track,
            youtube_url=track.source_url,
            rights_note=rights_note,
            apply_loudnorm=apply_loudnorm,
            user=user,
            db=db,
            audit_action="media.ytdlp_download",
        )
    except Exception as exc:
        release_failed_download(db, track_id, exc)
        raise
    return await place_requested_track(result, db, user.id)


async def download_after_approval(
    db: DatabaseSession, track_id: UUID, user: AdminUserWithCsrf
) -> None:
    """Run after the approval was answered, so a failure is only kept on the track."""
    async with approval_downloads:
        try:
            await download_requested_track(db, track_id, user)
        except HTTPException as exc:
            logger.warning("No audio for approved track %s: %s", track_id, exc.detail)
        except Exception:
            logger.exception("Downloading approved track %s failed", track_id)


@router.post("/upload", response_model=MediaUploadResponse)
async def upload_authorized_media(
    track_id: Annotated[UUID, Form()],
    file: Annotated[UploadFile, File()],
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    rights_confirmed: Annotated[bool, Form()] = True,
    rights_note: Annotated[str | None, Form(max_length=500)] = None,
    apply_loudnorm: Annotated[bool | None, Form()] = None,
):
    cleaned_rights_note = validate_rights_input(rights_confirmed, rights_note)

    track = db.get(Track, track_id)
    if track is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="곡을 찾을 수 없습니다.")
    approved_request = db.scalar(
        select(SongRequest.id).where(
            SongRequest.track_id == track.id,
            SongRequest.status == RequestStatus.APPROVED,
        )
    )
    if approved_request is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인된 신청곡에만 음원을 등록할 수 있습니다.",
        )
    if track.media_status == MediaStatus.READY or track.media_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 음원이 등록된 곡입니다.",
        )
    if track.media_status == MediaStatus.PROCESSING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 음원을 다운로드·처리 중입니다.",
        )

    result = await store_validated_media(
        track_id=track.id,
        track_title=track.title,
        track_artist=track.artist_or_channel,
        file=file,
        rights_note=cleaned_rights_note,
        user=user,
        db=db,
        audit_action="media.upload",
        apply_loudnorm=apply_loudnorm,
    )
    return await place_requested_track(result, db, user.id)


@router.post("/direct-upload", response_model=MediaUploadResponse)
async def direct_upload_authorized_media(
    title: Annotated[str, Form(min_length=1, max_length=300)],
    file: Annotated[UploadFile, File()],
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    artist_or_channel: Annotated[str | None, Form(max_length=300)] = None,
    rights_confirmed: Annotated[bool, Form()] = True,
    rights_note: Annotated[str | None, Form(max_length=500)] = None,
    apply_loudnorm: Annotated[bool | None, Form()] = None,
):
    cleaned_title = title.strip()
    if not cleaned_title:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="곡 제목을 입력해 주세요.",
        )
    cleaned_rights_note = validate_rights_input(rights_confirmed, rights_note)

    track = Track(
        title=cleaned_title,
        artist_or_channel=(artist_or_channel or "").strip() or None,
        media_status=MediaStatus.PENDING_ACQUISITION,
    )
    db.add(track)
    db.flush()

    try:
        return await store_validated_media(
            track_id=track.id,
            track_title=track.title,
            track_artist=track.artist_or_channel,
            file=file,
            rights_note=cleaned_rights_note,
            user=user,
            db=db,
            audit_action="media.direct_upload",
            apply_loudnorm=apply_loudnorm,
        )
    except Exception:
        db.rollback()
        raise


@router.post("/ytdlp", response_model=MediaUploadResponse)
async def download_approved_track_via_ytdlp(
    payload: YtDlpDownloadRequest,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    if not is_ytdlp_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="yt-dlp 다운로드 기능이 비활성화되어 있습니다. (.env의 YTDLP_ENABLED=true 필요)",
        )
    cleaned_rights_note = validate_rights_input(
        payload.rights_confirmed, payload.rights_note
    )

    track = db.scalar(
        select(Track).where(Track.id == payload.track_id).with_for_update()
    )
    if track is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="곡을 찾을 수 없습니다.")
    approved_request = db.scalar(
        select(SongRequest.id).where(
            SongRequest.track_id == track.id,
            SongRequest.status == RequestStatus.APPROVED,
        )
    )
    if approved_request is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인된 신청곡에만 yt-dlp 다운로드를 실행할 수 있습니다.",
        )
    if track.media_status == MediaStatus.READY or track.media_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 음원이 등록된 곡입니다.",
        )
    if track.media_status == MediaStatus.PROCESSING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 음원을 다운로드·처리 중입니다.",
        )
    if not track.source_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="이 곡에는 YouTube 주소가 등록되어 있지 않습니다.",
        )

    track_id = track.id
    if not claim_for_download(db, track_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 음원을 다운로드·처리 중이거나 등록된 곡입니다.",
        )
    return await download_requested_track(
        db,
        track_id,
        user,
        rights_note=cleaned_rights_note,
        apply_loudnorm=payload.apply_loudnorm,
    )


@router.post("/direct-ytdlp", response_model=MediaUploadResponse)
async def direct_download_via_ytdlp(
    payload: DirectYtDlpDownloadRequest,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    if not is_ytdlp_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="yt-dlp 다운로드 기능이 비활성화되어 있습니다. (.env의 YTDLP_ENABLED=true 필요)",
        )
    cleaned_title = payload.title.strip()
    if not cleaned_title:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="곡 제목을 입력해 주세요.",
        )
    cleaned_rights_note = validate_rights_input(
        payload.rights_confirmed, payload.rights_note
    )
    video_id = extract_youtube_video_id(payload.youtube_url)
    if video_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="올바른 YouTube 영상 주소를 입력해 주세요.",
        )
    canonical_url = canonical_youtube_url(video_id)

    existing = db.scalar(
        select(Track).where(Track.youtube_video_id == video_id).with_for_update()
    )
    created_new = False
    if existing is not None:
        if existing.media_status == MediaStatus.READY or existing.media_path:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="이미 음원이 등록된 YouTube 영상입니다.",
            )
        if existing.media_status == MediaStatus.PROCESSING:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="이미 음원을 다운로드·처리 중입니다.",
            )
        track = existing
        previous_status = track.media_status
        claimed = db.execute(
            update(Track)
            .where(
                Track.id == track.id,
                Track.media_status == previous_status,
                Track.media_status != MediaStatus.PROCESSING,
                Track.media_status != MediaStatus.READY,
                Track.media_path.is_(None),
            )
            .values(media_status=MediaStatus.PROCESSING)
        )
        db.commit()
        if claimed.rowcount != 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="이미 음원을 다운로드·처리 중이거나 등록된 YouTube 영상입니다.",
            )
        db.refresh(track)
    else:
        track = Track(
            youtube_video_id=video_id,
            source_url=canonical_url,
            title=cleaned_title,
            artist_or_channel=(payload.artist_or_channel or "").strip() or None,
            media_status=MediaStatus.PROCESSING,
        )
        db.add(track)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="이미 음원을 다운로드·처리 중이거나 등록된 YouTube 영상입니다.",
            ) from exc
        created_new = True
        previous_status = MediaStatus.PENDING_ACQUISITION

    track_id = track.id
    try:
        return await acquire_track_via_ytdlp(
            track=track,
            youtube_url=canonical_url,
            rights_note=cleaned_rights_note,
            apply_loudnorm=payload.apply_loudnorm,
            user=user,
            db=db,
            audit_action="media.direct_ytdlp_download",
            song_info=(cleaned_title, (payload.artist_or_channel or "").strip() or track.artist_or_channel),
        )
    except Exception:
        db.rollback()
        refreshed = db.get(Track, track_id)
        if refreshed is not None and refreshed.media_status == MediaStatus.PROCESSING:
            requested = db.scalar(
                select(SongRequest.id).where(SongRequest.track_id == track_id).limit(1)
            )
            # 받는 동안 누가 신청한 곡은 지우지 않고 음원 등록 대기에 남김
            if created_new and requested is None:
                db.delete(refreshed)
            else:
                refreshed.media_status = previous_status
            db.commit()
        raise
