from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from backend.app.auth_dependencies import CurrentUser, DatabaseSession, UserWithCsrf
from backend.app.models import ControlAuditLog, User
from backend.app.models.entities import RegistrationStatus, UserRole, utc_now
from backend.app.security import hash_password, new_csrf_token, reset_digest, verify_password
from backend.app.services.login_security import login_attempt_limiter


router = APIRouter(prefix="/api/auth", tags=["authentication"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=256)


class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=256)


class ResetPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    code: str = Field(min_length=1, max_length=64)
    new_password: str = Field(min_length=8, max_length=256)


class UserResponse(BaseModel):
    id: UUID
    name: str
    email: str
    role: str


def user_response(user: User) -> UserResponse:
    return UserResponse(id=user.id, name=user.name, email=user.email, role=user.role)


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(credentials: RegisterRequest, db: DatabaseSession):
    email = str(credentials.email).strip().lower()
    if db.scalar(select(User.id).where(func.lower(User.email) == email)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이 이메일로 이미 가입했거나 신청한 계정이 있습니다.",
        )

    user = User(
        name=credentials.name.strip(),
        email=email,
        password_hash=hash_password(credentials.password),
        role=UserRole.STUDENT,
        registration_status=RegistrationStatus.PENDING,
        is_active=False,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이 이메일로 이미 가입했거나 신청한 계정이 있습니다.",
        ) from exc
    return {
        "status": "pending_approval",
        "message": "가입 신청이 접수되었습니다. 관리자 승인 후 로그인할 수 있습니다.",
    }


@router.post("/login")
async def login(request: Request, credentials: LoginRequest, db: DatabaseSession):
    attempt_key = login_attempt_limiter.key(request, credentials.email)
    retry_after = login_attempt_limiter.retry_after(attempt_key)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.",
            headers={"Retry-After": str(retry_after)},
        )

    user = db.scalar(
        select(User).where(func.lower(User.email) == credentials.email.strip().lower())
    )
    if user is None:
        verify_password(credentials.password, None)
    if user is None or not verify_password(credentials.password, user.password_hash):
        login_attempt_limiter.record_failure(attempt_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="이메일 또는 비밀번호가 올바르지 않습니다.",
        )

    login_attempt_limiter.record_success(attempt_key)
    if user.registration_status == RegistrationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="가입 신청이 관리자 승인 대기 중입니다.",
        )
    if user.registration_status == RegistrationStatus.REJECTED:
        reason = (user.rejection_reason or "").strip()
        detail = "가입 신청이 승인되지 않았습니다. 관리자에게 문의해 주세요."
        if reason:
            detail = f"가입 신청이 반려되었습니다. 사유: {reason}"
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="이메일 또는 비밀번호가 올바르지 않습니다.",
        )
    csrf_token = new_csrf_token()
    request.session.clear()
    request.session.update({
        "user_id": str(user.id), "csrf_token": csrf_token, "session_version": user.session_version,
    })
    return {"user": user_response(user), "csrf_token": csrf_token}


@router.get("/me", response_model=UserResponse)
async def read_me(user: CurrentUser):
    return user_response(user)


@router.post("/logout")
async def logout(request: Request, user: UserWithCsrf):
    request.session.clear()
    return {"status": "logged_out"}


@router.post("/reset-password")
def reset_password(request: Request, credentials: ResetPasswordRequest, db: DatabaseSession):
    login_key = login_attempt_limiter.key(request, credentials.email)
    key = "reset:" + login_key
    retry = login_attempt_limiter.retry_after(key)
    if retry is not None:
        raise HTTPException(
            429, "시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.",
            headers={"Retry-After": str(retry)},
        )
    digest = reset_digest(credentials.code)
    if not credentials.new_password.strip() or reset_digest(credentials.new_password) == digest:
        raise HTTPException(422, "코드와 다른 새 비밀번호를 입력해 주세요.")

    criteria = (
        func.lower(User.email) == credentials.email.strip().lower(),
        User.role == UserRole.STUDENT,
        User.is_active.is_(True),
        User.registration_status == RegistrationStatus.APPROVED,
        User.reset_code_digest == digest,
    )
    student_id = db.scalar(
        select(User.id).where(*criteria, User.reset_expires_at > utc_now())
    )
    if student_id is not None:
        new_hash = hash_password(credentials.new_password)
        # A concurrent reissue or reset must invalidate this attempt, even during hashing.
        changed = db.execute(
            update(User)
            .where(User.id == student_id, *criteria, User.reset_expires_at > utc_now())
            .values(
                password_hash=new_hash, session_version=User.session_version + 1,
                reset_code_digest=None, reset_expires_at=None,
            )
        )
        if changed.rowcount == 1:
            db.add(ControlAuditLog(
                action="PASSWORD_RESET_COMPLETED", payload={"user_id": str(student_id)}
            ))
            db.commit()
            login_attempt_limiter.record_success(key)
            login_attempt_limiter.record_success(login_key)
            return {"status": "password_reset"}

    login_attempt_limiter.record_failure(key)
    raise HTTPException(400, "이메일 또는 코드가 올바르지 않거나 유효 시간이 지났습니다.")
