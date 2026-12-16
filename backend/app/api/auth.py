from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.auth_dependencies import CurrentUser, DatabaseSession, UserWithCsrf
from backend.app.models import User
from backend.app.models.entities import RegistrationStatus, UserRole
from backend.app.security import hash_password, new_csrf_token, verify_password


router = APIRouter(prefix="/api/auth", tags=["authentication"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=256)


class RegistrationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("이름을 입력해 주세요.")
        return normalized

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if any(char.isspace() for char in normalized):
            raise ValueError("올바른 이메일 주소를 입력해 주세요.")
        local, separator, domain = normalized.partition("@")
        if not separator or not local or "." not in domain or "@" in domain:
            raise ValueError("올바른 이메일 주소를 입력해 주세요.")
        return normalized


class UserResponse(BaseModel):
    id: UUID
    name: str
    email: str
    role: str


def user_response(user: User) -> UserResponse:
    return UserResponse(id=user.id, name=user.name, email=user.email, role=user.role)


@router.post("/register", status_code=status.HTTP_202_ACCEPTED)
async def register(credentials: RegistrationRequest, db: DatabaseSession):
    existing = db.scalar(
        select(User.id).where(func.lower(User.email) == credentials.email)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="이 이메일로 이미 가입했거나 신청한 계정이 있습니다.",
        )

    user = User(
        name=credentials.name,
        email=credentials.email,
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
    normalized_email = credentials.email.strip().lower()
    user = db.scalar(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    if user is None:
        verify_password(credentials.password, None)
    if user is None or not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="이메일 또는 비밀번호가 올바르지 않습니다.",
        )
    if user.registration_status == RegistrationStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="가입 신청이 관리자 승인 대기 중입니다.",
        )
    if user.registration_status == RegistrationStatus.REJECTED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="가입 신청이 승인되지 않았습니다. 관리자에게 문의해 주세요.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="이메일 또는 비밀번호가 올바르지 않습니다.",
        )

    csrf_token = new_csrf_token()
    request.session.clear()
    request.session.update({"user_id": str(user.id), "csrf_token": csrf_token})
    return {"user": user_response(user), "csrf_token": csrf_token}


@router.get("/me", response_model=UserResponse)
async def read_me(user: CurrentUser):
    return user_response(user)


@router.post("/logout")
async def logout(request: Request, user: UserWithCsrf):
    request.session.clear()
    return {"status": "logged_out"}
