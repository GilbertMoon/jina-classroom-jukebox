"""좋아요와 아쉬워요: 신청곡 목록과 지금 나오는 노래가 같은 방법으로 셈."""

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.models import SongRequest, Track, TrackDislike, TrackLike, User
from backend.app.models.entities import MediaStatus, RequestStatus, UserRole


def load_likers(db: Session, track_ids) -> dict[UUID, set[UUID]]:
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


def dislike_counts(db: Session) -> dict[UUID, int]:
    """Count dislikes per song. Only administrators may see the result."""
    return dict(
        db.execute(
            select(TrackDislike.track_id, func.count()).group_by(TrackDislike.track_id)
        ).tuples().all()
    )


def reactions_to_song(db: Session, song: str, user: User) -> dict[str, Any] | None:
    """Reactions to the current song, or None when nobody can react to it.

    Students get only their own dislike, not how many there are.
    """
    try:
        track = db.get(Track, UUID(song))
    except ValueError:
        return None
    if track is None or track.media_status != MediaStatus.READY:
        return None
    requests = list(
        db.scalars(
            select(SongRequest).where(
                SongRequest.track_id == track.id,
                SongRequest.status != RequestStatus.REJECTED,
            )
        )
    )
    people = supporters(requests, load_likers(db, [track.id]).get(track.id, set()))
    dislikers = set(
        db.scalars(select(TrackDislike.user_id).where(TrackDislike.track_id == track.id))
    )
    return {
        "track_id": song,
        "requested_by_me": any(item.user_id == user.id for item in requests),
        "like_count": len(people),
        "liked_by_me": user.id in people,
        "disliked_by_me": user.id in dislikers,
        "dislike_count": len(dislikers) if user.role == UserRole.ADMIN else None,
    }
