from datetime import datetime
from enum import StrEnum
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from backend.app.auth_dependencies import (
    AdminUser,
    AdminUserWithCsrf,
    CurrentUser,
    DatabaseSession,
    UserWithCsrf,
)
from backend.app.models import ControlAuditLog, SongRequest, Track, TrackLike, User
from backend.app.models.entities import MediaStatus, RequestStatus, utc_now
from backend.app.services.auto_playlist import PlacedTrack, place_ready_track
from backend.app.services.slack import notify_song_request
from backend.app.youtube import canonical_youtube_url, extract_youtube_video_id


router = APIRouter(prefix="/api/requests", tags=["song requests"])


class CreateSongRequest(BaseModel):
    youtube_url: str = Field(min_length=1, max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    artist_or_channel: str | None = Field(default=None, max_length=300)
    comment: str | None = Field(default=None, max_length=500)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("곡 제목을 입력해 주세요.")
        return cleaned


class SongRequestResponse(BaseModel):
    id: UUID
    youtube_url: str
    youtube_video_id: str
    title: str
    artist_or_channel: str | None
    comment: str | None
    status: RequestStatus
    media_status: MediaStatus
    reject_reason: str | None
    created_at: datetime


class RequesterSummary(BaseModel):
    name: str
    email: str
    status: RequestStatus


class CommunitySongRequestResponse(BaseModel):
    track_id: UUID
    youtube_url: str
    title: str
    artist_or_channel: str | None
    status: RequestStatus
    request_count: int
    requested_by_me: bool
    like_count: int
    liked_by_me: bool


class TrackLikeResponse(BaseModel):
    track_id: UUID
    like_count: int
    liked_by_me: bool


class AdminSongRequestResponse(SongRequestResponse):
    track_id: UUID
    media_original_filename: str | None
    requester_name: str
    requester_email: str
    request_count: int
    like_count: int
    requesters: list[RequesterSummary]
    reviewed_at: datetime | None
    playlist_name: str | None = None
    in_request_line: bool = False


class ReviewDecision(StrEnum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"


class ReviewSongRequest(BaseModel):
    decision: ReviewDecision
    reject_reason: str | None = Field(default=None, max_length=500)


def response_from_model(song_request: SongRequest) -> SongRequestResponse:
    track = song_request.track
    return SongRequestResponse(
        id=song_request.id,
        youtube_url=track.source_url or "",
        youtube_video_id=track.youtube_video_id or "",
        title=track.title,
        artist_or_channel=track.artist_or_channel,
        comment=song_request.comment,
        status=song_request.status,
        media_status=track.media_status,
        reject_reason=song_request.reject_reason,
        created_at=song_request.created_at,
    )


def load_likers(db, track_ids) -> dict[UUID, set[UUID]]:
    likers: dict[UUID, set[UUID]] = {}
    for track_id, user_id in db.execute(
        select(TrackLike.track_id, TrackLike.user_id).where(
            TrackLike.track_id.in_(track_ids)
        )
    ):
        likers.setdefault(track_id, set()).add(user_id)
    return likers


def supporters(group: list[SongRequest], likers: set[UUID]) -> set[UUID]:
    """신청했거나 좋아요를 누른 사람. 둘 다 한 사람도 한 번만 셉니다."""
    return likers | {
        item.user_id for item in group if item.status != RequestStatus.REJECTED
    }


def admin_response_from_model(
    song_request: SongRequest,
    grouped_requests: list[SongRequest],
    likers: set[UUID],
) -> AdminSongRequestResponse:
    basic = response_from_model(song_request)
    group = grouped_requests
    return AdminSongRequestResponse(
        **basic.model_dump(),
        track_id=song_request.track.id,
        media_original_filename=song_request.track.media_original_filename,
        requester_name=song_request.requester.name,
        requester_email=song_request.requester.email,
        request_count=len(group),
        like_count=len(supporters(group, likers)),
        requesters=[
            RequesterSummary(
                name=item.requester.name,
                email=item.requester.email,
                status=item.status,
            )
            for item in group
        ],
        reviewed_at=song_request.reviewed_at,
    )


def create_or_resubmit_request(
    db, user_id: UUID, track: Track, comment: str | None = None
) -> SongRequest:
    existing = db.scalar(
        select(SongRequest).where(
            SongRequest.user_id == user_id,
            SongRequest.track_id == track.id,
        )
    )
    if existing is not None and existing.status != RequestStatus.REJECTED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중이거나 이미 승인된 YouTube 영상입니다.",
        )
    cleaned_comment = (comment or "").strip() or None
    if existing is not None:
        existing.status = RequestStatus.PENDING
        existing.comment = cleaned_comment
        existing.reject_reason = None
        existing.reviewed_by = None
        existing.reviewed_at = None
        existing.created_at = utc_now()
        return existing
    song_request = SongRequest(
        user_id=user_id,
        track_id=track.id,
        comment=cleaned_comment,
    )
    db.add(song_request)
    return song_request


@router.post("", response_model=SongRequestResponse, status_code=status.HTTP_201_CREATED)
async def create_song_request(
    payload: CreateSongRequest,
    user: UserWithCsrf,
    db: DatabaseSession,
    tasks: BackgroundTasks,
):
    video_id = extract_youtube_video_id(payload.youtube_url)
    if video_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="올바른 YouTube 영상 주소를 입력해 주세요.",
        )

    track = db.scalar(select(Track).where(Track.youtube_video_id == video_id))
    if track is None:
        candidate = Track(
            youtube_video_id=video_id,
            source_url=canonical_youtube_url(video_id),
            title=payload.title,
            artist_or_channel=(payload.artist_or_channel or "").strip() or None,
        )
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            track = candidate
        except IntegrityError:
            track = db.scalar(select(Track).where(Track.youtube_video_id == video_id))
            if track is None:
                raise

    song_request = create_or_resubmit_request(
        db, user.id, track, payload.comment
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중이거나 이미 승인된 YouTube 영상입니다.",
        ) from exc
    db.refresh(song_request)
    song_request.track = track
    tasks.add_task(
        notify_song_request,
        f"{song_request.id}|{song_request.created_at.isoformat()}",
        track.title,
    )
    return response_from_model(song_request)


@router.get("/me", response_model=list[SongRequestResponse])
async def list_my_song_requests(user: CurrentUser, db: DatabaseSession):
    requests = db.scalars(
        select(SongRequest)
        .options(selectinload(SongRequest.track))
        .where(SongRequest.user_id == user.id)
        .order_by(SongRequest.created_at.desc())
    ).all()
    return [response_from_model(item) for item in requests]


@router.get("/community", response_model=list[CommunitySongRequestResponse])
async def list_community_song_requests(user: CurrentUser, db: DatabaseSession):
    requests = db.scalars(
        select(SongRequest)
        .options(selectinload(SongRequest.track))
        .where(SongRequest.status != RequestStatus.REJECTED)
        .order_by(SongRequest.created_at.desc())
    ).all()
    grouped: dict[UUID, list[SongRequest]] = {}
    for item in requests:
        grouped.setdefault(item.track_id, []).append(item)

    likers = load_likers(db, grouped.keys())
    responses = []
    for group in grouped.values():
        representative = next(
            (item for item in group if item.status == RequestStatus.PENDING),
            group[0],
        )
        people = supporters(group, likers.get(representative.track_id, set()))
        responses.append(
            CommunitySongRequestResponse(
                track_id=representative.track_id,
                youtube_url=representative.track.source_url or "",
                title=representative.track.title,
                artist_or_channel=representative.track.artist_or_channel,
                status=representative.status,
                request_count=len(group),
                requested_by_me=any(item.user_id == user.id for item in group),
                like_count=len(people),
                liked_by_me=user.id in people,
            )
        )
    return responses


def like_response(db, track_id: UUID, user_id: UUID) -> TrackLikeResponse:
    group = list(
        db.scalars(select(SongRequest).where(SongRequest.track_id == track_id))
    )
    people = supporters(group, load_likers(db, [track_id]).get(track_id, set()))
    return TrackLikeResponse(
        track_id=track_id,
        like_count=len(people),
        liked_by_me=user_id in people,
    )


@router.put("/tracks/{track_id}/like", response_model=TrackLikeResponse)
async def like_track(track_id: UUID, user: UserWithCsrf, db: DatabaseSession):
    requested = db.scalar(
        select(SongRequest.id)
        .where(
            SongRequest.track_id == track_id,
            SongRequest.status != RequestStatus.REJECTED,
        )
        .limit(1)
    )
    if requested is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="신청곡 목록에 없는 곡입니다.",
        )
    user_id = user.id
    already = db.scalar(
        select(TrackLike.id).where(
            TrackLike.user_id == user_id, TrackLike.track_id == track_id
        )
    )
    if already is None:
        db.add(TrackLike(user_id=user_id, track_id=track_id))
        try:
            db.commit()
        except IntegrityError:
            # 두 번 빠르게 눌러 이미 들어간 경우라 그대로 성공으로 봄
            db.rollback()
    return like_response(db, track_id, user_id)


@router.delete("/tracks/{track_id}/like", response_model=TrackLikeResponse)
async def unlike_track(track_id: UUID, user: UserWithCsrf, db: DatabaseSession):
    user_id = user.id
    db.execute(
        delete(TrackLike).where(
            TrackLike.user_id == user_id, TrackLike.track_id == track_id
        )
    )
    db.commit()
    return like_response(db, track_id, user_id)


@router.post(
    "/tracks/{track_id}/join",
    response_model=SongRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def join_community_song_request(
    track_id: UUID, user: UserWithCsrf, db: DatabaseSession
):
    track = db.get(Track, track_id)
    pending_exists = db.scalar(
        select(SongRequest.id).where(
            SongRequest.track_id == track_id,
            SongRequest.status == RequestStatus.PENDING,
        )
    )
    if track is None or pending_exists is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중인 신청곡만 함께 신청할 수 있습니다.",
        )
    song_request = create_or_resubmit_request(db, user.id, track)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중이거나 이미 승인된 YouTube 영상입니다.",
        ) from exc
    db.refresh(song_request)
    song_request.track = track
    return response_from_model(song_request)


@router.delete("/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_song_request(
    request_id: UUID, user: UserWithCsrf, db: DatabaseSession
):
    song_request = db.scalar(
        select(SongRequest).where(
            SongRequest.id == request_id,
            SongRequest.user_id == user.id,
        )
    )
    if song_request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신청곡을 찾을 수 없습니다.")
    if song_request.status != RequestStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중인 신청곡만 취소할 수 있습니다.",
        )
    db.delete(song_request)
    db.commit()


@router.get("", response_model=list[AdminSongRequestResponse])
async def list_all_song_requests(user: AdminUser, db: DatabaseSession):
    requests = db.scalars(
        select(SongRequest)
        .options(
            selectinload(SongRequest.track),
            selectinload(SongRequest.requester),
        )
        .order_by(SongRequest.created_at.desc())
    ).all()
    grouped: dict[UUID, list[SongRequest]] = {}
    for item in requests:
        grouped.setdefault(item.track_id, []).append(item)

    likers = load_likers(db, grouped.keys())
    responses = []
    for track_id, group in grouped.items():
        representative = next(
            (item for item in group if item.status == RequestStatus.PENDING),
            group[0],
        )
        responses.append(
            admin_response_from_model(
                representative, group, likers.get(track_id, set())
            )
        )
    return responses


@router.post("/{request_id}/review", response_model=AdminSongRequestResponse)
async def review_song_request(
    request_id: UUID,
    payload: ReviewSongRequest,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
):
    return await apply_song_review(request_id, payload, user, db)


async def apply_song_review(
    request_id: UUID,
    payload: ReviewSongRequest,
    user: User,
    db: DatabaseSession,
    *,
    expected_created_at: datetime | None = None,
) -> AdminSongRequestResponse:
    track_id = db.scalar(select(SongRequest.track_id).where(SongRequest.id == request_id))
    if track_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신청곡을 찾을 수 없습니다.")
    # Serialize reviews of the same song, including clicks from different Slack messages.
    db.execute(select(Track.id).where(Track.id == track_id).with_for_update()).first()
    song_request = db.scalar(
        select(SongRequest)
        .options(
            selectinload(SongRequest.track),
            selectinload(SongRequest.requester),
        )
        .where(SongRequest.id == request_id)
        .with_for_update()
    )
    if song_request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="신청곡을 찾을 수 없습니다.")
    if expected_created_at is not None and (
        song_request.created_at != expected_created_at
        or song_request.status != RequestStatus.PENDING
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="현재 승인 대기 중인 신청이 아닙니다.")
    pending_requests = list(
        db.scalars(
            select(SongRequest)
            .options(
                selectinload(SongRequest.track),
                selectinload(SongRequest.requester),
            )
            .where(
                SongRequest.track_id == song_request.track_id,
                SongRequest.status == RequestStatus.PENDING,
            )
            .with_for_update()
        )
    )
    if not pending_requests:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 검토가 끝난 신청곡입니다.",
        )

    reject_reason = (payload.reject_reason or "").strip()
    if payload.decision == ReviewDecision.REJECT and not reject_reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="반려할 때는 사유를 입력해 주세요.",
        )

    reviewed_at = utc_now()
    for pending_request in pending_requests:
        if payload.decision == ReviewDecision.APPROVE:
            pending_request.status = RequestStatus.APPROVED
            pending_request.reject_reason = None
            # 예전에 음원을 받아 둔 곡을 다시 신청한 경우에는 그대로 틀 수 있음
            if pending_request.track.media_status != MediaStatus.READY:
                pending_request.track.media_status = MediaStatus.PENDING_ACQUISITION
        else:
            pending_request.status = RequestStatus.REJECTED
            pending_request.reject_reason = reject_reason
        pending_request.reviewed_by = user.id
        pending_request.reviewed_at = reviewed_at

    db.add(
        ControlAuditLog(
            admin_id=user.id,
            action=f"request.{payload.decision.value.lower()}",
            payload={
                "request_id": str(pending_requests[0].id),
                "request_ids": [str(item.id) for item in pending_requests],
                "track_id": str(song_request.track_id),
                "reject_reason": reject_reason or None,
            },
        )
    )
    db.commit()
    for pending_request in pending_requests:
        db.refresh(pending_request)
    track_id = pending_requests[0].track_id
    response = admin_response_from_model(
        pending_requests[0],
        pending_requests,
        load_likers(db, [track_id]).get(track_id, set()),
    )
    if response.status == RequestStatus.APPROVED and response.media_status == MediaStatus.READY:
        placed: PlacedTrack = await run_in_threadpool(place_ready_track, db, track_id, user.id)
        response.playlist_name = placed.playlist_name
        response.in_request_line = placed.in_request_line
    return response
