from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.app.auth_dependencies import AdminUserWithCsrf, DatabaseSession
from backend.app.models import ControlAuditLog, User
from backend.app.models.entities import RegistrationStatus, UserRole


router = APIRouter(prefix="/api/admin/registrations", tags=["registrations"])


class PendingRegistration(BaseModel):
    id: UUID
    name: str
    email: str
    created_at: datetime


class RegistrationReviewRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    reject_reason: str | None = Field(default=None, max_length=500)


@router.get("/pending", response_model=list[PendingRegistration])
async def list_pending_registrations(
    admin: AdminUserWithCsrf, db: DatabaseSession
) -> list[PendingRegistration]:
    users = db.scalars(
        select(User)
        .where(
            User.role == UserRole.STUDENT,
            User.registration_status == RegistrationStatus.PENDING,
        )
        .order_by(User.created_at.asc())
    ).all()
    return [
        PendingRegistration(
            id=user.id,
            name=user.name,
            email=user.email,
            created_at=user.created_at,
        )
        for user in users
    ]


@router.post("/{registration_id}/review")
async def review_registration(
    registration_id: UUID,
    decision: RegistrationReviewRequest,
    admin: AdminUserWithCsrf,
    db: DatabaseSession,
):
    reason = (decision.reject_reason or "").strip()
    if decision.decision == "REJECT" and not reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="반려 사유를 입력해 주세요.",
        )

    user = db.scalar(
        select(User)
        .where(User.id == registration_id)
        .with_for_update()
    )
    if user is None or user.role != UserRole.STUDENT:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="가입 신청을 찾을 수 없습니다.",
        )
    if user.registration_status != RegistrationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이미 처리된 가입 신청입니다.",
        )

    approved = decision.decision == "APPROVE"
    user.registration_status = (
        RegistrationStatus.APPROVED if approved else RegistrationStatus.REJECTED
    )
    user.is_active = approved
    db.add(
        ControlAuditLog(
            admin_id=admin.id,
            action=(
                "student_registration.approve"
                if approved
                else "student_registration.reject"
            ),
            payload={
                "user_id": str(user.id),
                "reason": None if approved else reason,
            },
        )
    )
    db.commit()
    return {"id": str(user.id), "registration_status": user.registration_status}
