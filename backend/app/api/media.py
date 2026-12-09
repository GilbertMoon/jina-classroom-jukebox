import hashlib
import os
from pathlib import Path
import tempfile
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from backend.app.auth_dependencies import AdminUser, AdminUserWithCsrf, DatabaseSession
from backend.app.config import (
    get_max_media_size_bytes,
    get_media_root,
    get_ytdlp_timeout_seconds,
    is_loudnorm_enabled,
    is_loudnorm_on_upload_enabled,
    is_ytdlp_enabled,
)
from backend.app.models import ControlAuditLog, SongRequest, Track
from backend.app.models.entities import MediaStatus, RequestStatus
from backend.app.services.media import (
    MediaAnalyzerUnavailable,
    MediaProcessingError,
    MediaValidationError,
    audio_loudness_normalizer,
    manual_upload_provider,
    media_filename,
    ytdlp_acquisition_provider,
)
from backend.app.youtube import canonical_youtube_url, extract_youtube_video_id


router = APIRouter(prefix="/api/media", tags=["media"])
ALLOWED_EXTENSIONS = {".mp3", ".ogg", ".flac"}
CHUNK_SIZE = 1024 * 1024


class MediaUploadResponse(BaseModel):
    track_id: UUID
    status: MediaStatus
    original_filename: str
    size_bytes: int
    duration_seconds: int
    sha256: str
    loudnorm_applied: bool = False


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
        .order_by(Track.created_at.desc())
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
    original_filename = safe_original_filename(file.filename)
    extension = Path(original_filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="MP3, OGG 또는 FLAC 파일만 등록할 수 있습니다.",
        )

    should_normalize = (
        is_loudnorm_on_upload_enabled() if apply_loudnorm is None else apply_loudnorm
    ) and is_loudnorm_enabled()

    media_root = get_media_root()
    media_root.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".upload-", suffix=extension, dir=media_root
    )
    temporary_path = Path(temporary_name)
    normalized_path: Path | None = None
    final_path = media_root / media_filename(track_id, extension)
    size_bytes = 0
    digest = hashlib.sha256()

    try:
        with os.fdopen(descriptor, "wb") as destination:
            while chunk := await file.read(CHUNK_SIZE):
                size_bytes += len(chunk)
                if size_bytes > get_max_media_size_bytes():
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="파일이 허용된 최대 크기를 초과했습니다.",
                    )
                digest.update(chunk)
                destination.write(chunk)
        if size_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="빈 파일은 등록할 수 없습니다.",
            )

        try:
            inspection = await run_in_threadpool(
                manual_upload_provider.inspect, temporary_path, extension
            )
        except MediaAnalyzerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc

        source_for_final = temporary_path
        sha256 = digest.hexdigest()

        if should_normalize:
            norm_fd, norm_name = tempfile.mkstemp(
                prefix=".norm-", suffix=extension, dir=media_root
            )
            os.close(norm_fd)
            normalized_path = Path(norm_name)
            try:
                await run_in_threadpool(
                    audio_loudness_normalizer.normalize,
                    temporary_path,
                    normalized_path,
                    extension,
                    apply_loudnorm=True,
                    title=track_title,
                    artist=track_artist,
                    timeout_seconds=get_ytdlp_timeout_seconds(),
                )
            except MediaProcessingError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
                ) from exc
            sha256, size_bytes = hash_and_size(normalized_path)
            if size_bytes > get_max_media_size_bytes():
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="정규화된 파일이 허용된 최대 크기를 초과했습니다.",
                )
            try:
                inspection = await run_in_threadpool(
                    manual_upload_provider.inspect, normalized_path, extension
                )
            except MediaAnalyzerUnavailable as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except MediaValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
                ) from exc
            source_for_final = normalized_path

        # Re-read under a row lock after analysis so another upload cannot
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
        duplicate = db.scalar(
            select(Track).where(Track.sha256 == sha256, Track.id != track.id)
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="같은 음원 파일이 다른 곡에 이미 등록되어 있습니다.",
            )

        # A setgid media directory gives the MPD group read access.
        if os.name == "posix":
            source_for_final.chmod(0o640)
        os.replace(source_for_final, final_path)
        track.media_path = final_path.name
        track.sha256 = sha256
        track.rights_status = "CONFIRMED"
        track.rights_note = rights_note
        track.media_original_filename = original_filename
        track.media_content_type = file.content_type
        track.media_size_bytes = final_path.stat().st_size
        track.duration_seconds = inspection.duration_seconds
        track.media_status = MediaStatus.READY
        db.add(
            ControlAuditLog(
                admin_id=user.id,
                action=audit_action,
                payload={
                    "track_id": str(track.id),
                    "title": track.title,
                    "filename": original_filename,
                    "size_bytes": track.media_size_bytes,
                    "sha256": sha256,
                    "replay_gain_db": inspection.gain_db,
                    "loudnorm_applied": should_normalize,
                },
            )
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="동시에 등록된 동일 음원이 있어 저장하지 않았습니다.",
            ) from exc
        except SQLAlchemyError:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise

        return MediaUploadResponse(
            track_id=track.id,
            status=track.media_status,
            original_filename=original_filename,
            size_bytes=track.media_size_bytes,
            duration_seconds=inspection.duration_seconds,
            sha256=sha256,
            loudnorm_applied=should_normalize,
        )
    finally:
        await file.close()
        temporary_path.unlink(missing_ok=True)
        if normalized_path is not None:
            normalized_path.unlink(missing_ok=True)


async def acquire_track_via_ytdlp(
    *,
    track: Track,
    youtube_url: str,
    rights_note: str | None,
    apply_loudnorm: bool,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    audit_action: str,
) -> MediaUploadResponse:
    should_normalize = apply_loudnorm and is_loudnorm_enabled()
    media_root = get_media_root()
    media_root.mkdir(parents=True, exist_ok=True)
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=".ytdlp-out-", suffix=".mp3", dir=media_root
    )
    os.close(temp_fd)
    temporary_path = Path(temp_name)
    final_path = media_root / media_filename(track.id, ".mp3")
    max_size_bytes = get_max_media_size_bytes()
    max_size_mb = max(1, max_size_bytes // (1024 * 1024))

    try:
        try:
            await run_in_threadpool(
                ytdlp_acquisition_provider.download_to_mp3,
                youtube_url,
                temporary_path,
                apply_loudnorm=should_normalize,
                title=track.title,
                artist=track.artist_or_channel,
                max_size_mb=max_size_mb,
                timeout_seconds=get_ytdlp_timeout_seconds(),
            )
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        except MediaProcessingError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
            ) from exc

        sha256, size_bytes = hash_and_size(temporary_path)
        if size_bytes == 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="다운로드된 음원 파일이 비어 있습니다.",
            )
        if size_bytes > max_size_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="다운로드된 파일이 허용된 최대 크기를 초과했습니다.",
            )

        try:
            inspection = await run_in_threadpool(
                manual_upload_provider.inspect, temporary_path, ".mp3"
            )
        except MediaAnalyzerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except MediaValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc

        duplicate = db.scalar(
            select(Track).where(Track.sha256 == sha256, Track.id != track.id)
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="같은 음원 파일이 다른 곡에 이미 등록되어 있습니다.",
            )

        original_filename = f"{track.youtube_video_id or track.id}.mp3"
        if os.name == "posix":
            temporary_path.chmod(0o640)
        os.replace(temporary_path, final_path)
        track.media_path = final_path.name
        track.sha256 = sha256
        track.rights_status = "CONFIRMED"
        track.rights_note = rights_note
        track.media_original_filename = original_filename
        track.media_content_type = "audio/mpeg"
        track.media_size_bytes = final_path.stat().st_size
        track.duration_seconds = inspection.duration_seconds
        track.media_status = MediaStatus.READY
        db.add(
            ControlAuditLog(
                admin_id=user.id,
                action=audit_action,
                payload={
                    "track_id": str(track.id),
                    "title": track.title,
                    "youtube_video_id": track.youtube_video_id,
                    "filename": original_filename,
                    "size_bytes": track.media_size_bytes,
                    "sha256": sha256,
                    "replay_gain_db": inspection.gain_db,
                    "loudnorm_applied": should_normalize,
                },
            )
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="동시에 등록된 동일 음원이 있어 저장하지 않았습니다.",
            ) from exc
        except SQLAlchemyError:
            db.rollback()
            final_path.unlink(missing_ok=True)
            raise

        return MediaUploadResponse(
            track_id=track.id,
            status=track.media_status,
            original_filename=original_filename,
            size_bytes=track.media_size_bytes,
            duration_seconds=inspection.duration_seconds,
            sha256=sha256,
            loudnorm_applied=should_normalize,
        )
    finally:
        temporary_path.unlink(missing_ok=True)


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

    return await store_validated_media(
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

    track = db.get(Track, payload.track_id)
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

    track.media_status = MediaStatus.PROCESSING
    db.commit()

    try:
        return await acquire_track_via_ytdlp(
            track=track,
            youtube_url=track.source_url,
            rights_note=cleaned_rights_note,
            apply_loudnorm=payload.apply_loudnorm,
            user=user,
            db=db,
            audit_action="media.ytdlp_download",
        )
    except Exception:
        db.rollback()
        refreshed = db.get(Track, payload.track_id)
        if refreshed is not None and refreshed.media_status == MediaStatus.PROCESSING:
            refreshed.media_status = MediaStatus.PENDING_ACQUISITION
            db.commit()
        raise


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

    existing = db.scalar(select(Track).where(Track.youtube_video_id == video_id))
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
        track.media_status = MediaStatus.PROCESSING
        db.commit()
    else:
        track = Track(
            youtube_video_id=video_id,
            source_url=canonical_url,
            title=cleaned_title,
            artist_or_channel=(payload.artist_or_channel or "").strip() or None,
            media_status=MediaStatus.PROCESSING,
        )
        db.add(track)
        db.commit()
        created_new = True
        previous_status = MediaStatus.PENDING_ACQUISITION

    try:
        return await acquire_track_via_ytdlp(
            track=track,
            youtube_url=canonical_url,
            rights_note=cleaned_rights_note,
            apply_loudnorm=payload.apply_loudnorm,
            user=user,
            db=db,
            audit_action="media.direct_ytdlp_download",
        )
    except Exception:
        db.rollback()
        refreshed = db.get(Track, track.id)
        if refreshed is not None and refreshed.media_status == MediaStatus.PROCESSING:
            if created_new:
                db.delete(refreshed)
            else:
                refreshed.media_status = previous_status
            db.commit()
        raise
