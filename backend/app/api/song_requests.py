from datetime import datetime
from enum import StrEnum
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from starlette.concurrency import run_in_threadpool

from backend.app.api.media import claim_for_download, download_after_approval
from backend.app.api.player import run_player_command
from backend.app.auth_dependencies import (
    AdminUser,
    AdminUserWithCsrf,
    CurrentUser,
    DatabaseSession,
    UserWithCsrf,
)
from backend.app.config import is_ytdlp_enabled
from backend.app.models import ControlAuditLog, SongRequest, Track, TrackDislike, TrackLike, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole, utc_now
from backend.app.services.auto_playlist import PlacedTrack, place_ready_track
from backend.app.services.emergency import playback_lock
from backend.app.services.reactions import dislike_counts, load_likers, supporters
from backend.app.services.slack import notify_song_request
from backend.app.services.song_removal import (
    remove_if_disliked,
    remove_song,
    take_out_of_queue,
)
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
    # 반려가 아니라, 승인된 뒤에 자정 정리나 아쉬워요로 저절로 빠진 신청
    taken_off: bool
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
    disliked_by_me: bool
    # 관리자에게만 채워서 보냄
    dislike_count: int | None = None


class TrackLikeResponse(BaseModel):
    track_id: UUID
    like_count: int
    liked_by_me: bool


class TrackDislikeResponse(TrackLikeResponse):
    """아쉬워요 개수는 학생에게 보이지 않도록 응답에도 넣지 않음."""

    disliked_by_me: bool
    removed: bool = False


class WithdrawnRequestResponse(BaseModel):
    # 다른 사람도 신청한 곡이면 내 신청만 빠지고 노래는 남음
    removed: bool


class ClearRequests(BaseModel):
    request_ids: list[UUID] = Field(min_length=1, max_length=1000)


class ClearedRequestsResponse(BaseModel):
    cleared: int


class AdminSongRequestResponse(SongRequestResponse):
    track_id: UUID
    media_original_filename: str | None
    media_error: str | None
    requester_name: str
    requester_email: str
    request_count: int
    like_count: int
    dislike_count: int = 0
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
        taken_off=(
            song_request.status == RequestStatus.REJECTED and song_request.reviewed_by is None
        ),
        created_at=song_request.created_at,
    )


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
        media_error=song_request.track.media_error,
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
        existing.is_hidden = False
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
        user.name,
        needs_download=(
            is_ytdlp_enabled()
            and track.source_url is not None
            and track.media_path is None
            and track.media_status not in (MediaStatus.READY, MediaStatus.PROCESSING)
        ),
    )
    return response_from_model(song_request)


@router.get("/me", response_model=list[SongRequestResponse])
async def list_my_song_requests(user: CurrentUser, db: DatabaseSession):
    requests = db.scalars(
        select(SongRequest)
        .options(selectinload(SongRequest.track))
        .where(SongRequest.user_id == user.id, SongRequest.is_hidden.is_(False))
        .order_by(SongRequest.created_at.desc())
    ).all()
    return [response_from_model(item) for item in requests]


@router.post("/me/clear", response_model=ClearedRequestsResponse)
async def clear_my_finished_requests(
    payload: ClearRequests, user: UserWithCsrf, db: DatabaseSession
):
    """빠졌거나 반려된 내 신청을 내 목록에서만 지움. 관리자의 기록은 남김.

    화면에 보이던 신청만 받아서, 그사이 새로 반려된 신청을 못 보고 지우지 않게 함.
    """
    cleared = db.execute(
        update(SongRequest)
        .where(
            SongRequest.id.in_(payload.request_ids),
            SongRequest.user_id == user.id,
            SongRequest.status == RequestStatus.REJECTED,
            SongRequest.is_hidden.is_(False),
        )
        .values(is_hidden=True)
    ).rowcount
    db.commit()
    return ClearedRequestsResponse(cleared=cleared)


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
    disliked = set(
        db.scalars(select(TrackDislike.track_id).where(TrackDislike.user_id == user.id))
    )
    counts = dislike_counts(db) if user.role == UserRole.ADMIN else None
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
                disliked_by_me=representative.track_id in disliked,
                dislike_count=(
                    None if counts is None else counts.get(representative.track_id, 0)
                ),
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


def _clear_reaction(
    db, reaction: type[TrackLike] | type[TrackDislike], track_id: UUID, user_id: UUID
) -> None:
    db.execute(
        delete(reaction).where(reaction.user_id == user_id, reaction.track_id == track_id)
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
        # 신청 없이 관리자가 올린 곡도 지금 나오는 노래에서 누를 수 있음
        track = db.get(Track, track_id)
        if track is None or track.media_status != MediaStatus.READY:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="목록에 없는 곡입니다.",
            )
    user_id = user.id
    _clear_reaction(db, TrackDislike, track_id, user_id)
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
    _clear_reaction(db, TrackLike, track_id, user_id)
    db.commit()
    return like_response(db, track_id, user_id)


@router.put("/tracks/{track_id}/dislike", response_model=TrackDislikeResponse)
def dislike_track(track_id: UUID, user: UserWithCsrf, db: DatabaseSession):
    """아쉬워요를 남기고, 충분히 모였으면 노래를 모든 목록에서 뺌."""
    user_id = user.id
    with playback_lock:
        track = db.get(Track, track_id, populate_existing=True)
        requesters = db.scalars(
            select(SongRequest.user_id).where(
                SongRequest.track_id == track_id,
                SongRequest.status != RequestStatus.REJECTED,
            )
        ).all()
        if track is None or not (requesters or track.media_status == MediaStatus.READY):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="목록에 없는 곡입니다.",
            )
        if user_id in requesters:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="내가 신청한 곡에는 아쉬워요를 누를 수 없습니다.",
            )
        _clear_reaction(db, TrackLike, track_id, user_id)
        _clear_reaction(db, TrackDislike, track_id, user_id)
        db.add(TrackDislike(user_id=user_id, track_id=track_id))
        db.commit()
        removed = remove_if_disliked(db, track_id)
    return TrackDislikeResponse(
        **like_response(db, track_id, user_id).model_dump(),
        disliked_by_me=True,
        removed=removed,
    )


@router.delete("/tracks/{track_id}/dislike", response_model=TrackDislikeResponse)
def undo_dislike(track_id: UUID, user: UserWithCsrf, db: DatabaseSession):
    user_id = user.id
    _clear_reaction(db, TrackDislike, track_id, user_id)
    db.commit()
    return TrackDislikeResponse(
        **like_response(db, track_id, user_id).model_dump(), disliked_by_me=False
    )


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


@router.post("/{request_id}/withdraw", response_model=WithdrawnRequestResponse)
def withdraw_song_request(request_id: UUID, user: UserWithCsrf, db: DatabaseSession):
    """승인된 내 신청을 거두고, 나만 신청한 곡이면 관리자가 삭제한 것처럼 모든 목록에서 뺌."""
    user_id = user.id
    with playback_lock:
        song_request = db.scalar(
            select(SongRequest)
            .where(SongRequest.id == request_id, SongRequest.user_id == user_id)
            .with_for_update()
        )
        if song_request is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="신청곡을 찾을 수 없습니다."
            )
        if song_request.status != RequestStatus.APPROVED:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="승인된 신청곡만 뺄 수 있습니다.",
            )
        track_id = song_request.track_id
        wanted_by_others = db.scalar(
            select(SongRequest.id)
            .where(
                SongRequest.track_id == track_id,
                SongRequest.user_id != user_id,
                SongRequest.status != RequestStatus.REJECTED,
            )
            .limit(1)
        ) is not None
        if not wanted_by_others:
            # 재생기에 연결할 수 없으면 신청도 그대로 두어 다시 뺄 수 있게 함
            run_player_command(take_out_of_queue, str(track_id))
        db.delete(song_request)
        db.flush()
        if wanted_by_others:
            db.commit()
        else:
            remove_song(
                db,
                track_id,
                action="player.song_withdrawn",
                reason="신청한 사람이 노래를 뺐어요.",
            )
    return WithdrawnRequestResponse(removed=not wanted_by_others)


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
    counts = dislike_counts(db)
    responses = []
    for track_id, group in grouped.items():
        # Keep an unrelated manual rejection from hiding a removed or active request.
        representative = min(group, key=lambda item: (
            item.status != RequestStatus.PENDING,
            item.status != RequestStatus.APPROVED,
            item.reviewed_by is not None,
        ))
        response = admin_response_from_model(
            representative, group, likers.get(track_id, set())
        )
        response.dislike_count = counts.get(track_id, 0)
        responses.append(response)
    return responses


@router.post("/{request_id}/review", response_model=AdminSongRequestResponse)
async def review_song_request(
    request_id: UUID,
    payload: ReviewSongRequest,
    user: AdminUserWithCsrf,
    db: DatabaseSession,
    background_tasks: BackgroundTasks,
):
    return await apply_song_review(request_id, payload, user, db, background_tasks)


def start_download(
    db: DatabaseSession, track_id: UUID, user: User, background_tasks: BackgroundTasks
) -> bool:
    """Fetch the audio of an approved song after the answer, unless someone already does."""
    if not (is_ytdlp_enabled() and claim_for_download(db, track_id)):
        return False
    background_tasks.add_task(download_after_approval, db, track_id, user)
    return True


async def apply_song_review(
    request_id: UUID,
    payload: ReviewSongRequest,
    user: User,
    db: DatabaseSession,
    background_tasks: BackgroundTasks,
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
    track = db.get(
        Track, song_request.track_id, with_for_update=True, populate_existing=True
    )
    for pending_request in pending_requests:
        if payload.decision == ReviewDecision.APPROVE:
            pending_request.status = RequestStatus.APPROVED
            pending_request.reject_reason = None
            # 예전에 음원을 받아 둔 곡을 다시 신청한 경우에는 그대로 틀 수 있음
            # 이미 받고 있는 곡은 그대로 두어 두 번 받지 않게 함
            if track.media_status not in (MediaStatus.READY, MediaStatus.PROCESSING):
                track.media_status = (
                    MediaStatus.READY if track.media_path else MediaStatus.PENDING_ACQUISITION
                )
                track.media_error = None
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
    elif response.status == RequestStatus.APPROVED and start_download(
        db, track_id, user, background_tasks
    ):
        # 승인은 이미 저장됐으므로 여기서 문제가 생겨도 곡은 음원 등록 대기에 남음
        response.media_status = MediaStatus.PROCESSING
        response.media_error = None
    return response
