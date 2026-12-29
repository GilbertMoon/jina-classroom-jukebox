from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from backend.app.auth_dependencies import AdminUser, AdminUserWithCsrf, DatabaseSession
from backend.app.models import ControlAuditLog, User
from backend.app.models.entities import RegistrationStatus, UserRole, utc_now
from backend.app.security import new_reset_code, reset_digest


router = APIRouter(prefix="/api/users", tags=["users"])


class StudentSummary(BaseModel):
    id: UUID
    name: str
    email: str


class RejectUserRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


@router.get("/pending", response_model=list[StudentSummary])
async def pending_users(db: DatabaseSession, admin: AdminUser):
    return list(
        db.scalars(
            select(User)
            .where(
                User.role == UserRole.STUDENT,
                User.registration_status == RegistrationStatus.PENDING,
            )
            .order_by(User.created_at)
        )
    )


@router.post("/{user_id}/approve", response_model=StudentSummary)
async def approve_user(user_id: UUID, db: DatabaseSession, admin: AdminUserWithCsrf):
    user = db.get(User, user_id)
    if user is None or user.role != UserRole.STUDENT:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="승인할 학생을 찾을 수 없습니다.")
    if user.registration_status != RegistrationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중인 가입 신청이 아닙니다.",
        )
    user.is_active = True
    user.registration_status = RegistrationStatus.APPROVED
    user.rejection_reason = None
    db.add(
        ControlAuditLog(
            admin_id=admin.id,
            action="USER_APPROVED",
            payload={"user_id": str(user.id), "email": user.email},
        )
    )
    db.commit()
    db.refresh(user)
    return user


@router.post("/{user_id}/reject", response_model=StudentSummary)
async def reject_user(
    user_id: UUID,
    decision: RejectUserRequest,
    db: DatabaseSession,
    admin: AdminUserWithCsrf,
):
    reason = decision.reason.strip()
    if not reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="반려 사유를 입력해 주세요.",
        )
    user = db.get(User, user_id)
    if user is None or user.role != UserRole.STUDENT:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="반려할 학생을 찾을 수 없습니다.",
        )
    if user.registration_status != RegistrationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="승인 대기 중인 가입 신청이 아닙니다.",
        )
    user.is_active = False
    user.registration_status = RegistrationStatus.REJECTED
    user.rejection_reason = reason
    db.add(
        ControlAuditLog(
            admin_id=admin.id,
            action="USER_REJECTED",
            payload={"user_id": str(user.id), "email": user.email, "reason": reason},
        )
    )
    db.commit()
    db.refresh(user)
    return user


@router.get("/students", response_model=list[StudentSummary])
def active_students(db: DatabaseSession, admin: AdminUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return list(db.scalars(
        select(User).where(
            User.role == UserRole.STUDENT,
            User.is_active.is_(True),
            User.registration_status == RegistrationStatus.APPROVED,
        ).order_by(User.name, User.email)
    ))


@router.post("/{user_id}/password-reset")
def issue_password_reset(
    user_id: UUID, db: DatabaseSession, admin: AdminUserWithCsrf, response: Response,
):
    student = db.scalar(
        select(User).where(
            User.id == user_id,
            User.role == UserRole.STUDENT,
            User.is_active.is_(True),
            User.registration_status == RegistrationStatus.APPROVED,
        ).with_for_update()
    )
    if student is None:
        raise HTTPException(404, "승인된 학생 계정을 찾을 수 없습니다.")
    code = new_reset_code()
    expires_at = utc_now() + timedelta(minutes=15)
    student.password_hash = None
    student.session_version += 1
    student.reset_code_digest = reset_digest(code)
    student.reset_expires_at = expires_at
    db.add(ControlAuditLog(
        admin_id=admin.id, action="PASSWORD_RESET_ISSUED", payload={"user_id": str(student.id)}
    ))
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"code": code, "expires_at": expires_at}
