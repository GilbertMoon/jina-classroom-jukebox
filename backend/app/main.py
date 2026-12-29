import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from backend.app.api.auth import router as auth_router
from backend.app.api.health import router as health_router
from backend.app.api.media import router as media_router
from backend.app.api.player import router as player_router
from backend.app.api.playlists import router as playlists_router
from backend.app.api.song_requests import router as song_requests_router
from backend.app.api.slack import router as slack_router
from backend.app.api.schedules import router as schedules_router
from backend.app.api.tracks import router as tracks_router
from backend.app.api.users import router as users_router
from backend.app.api.wish_list import router as wish_list_router
from backend.app.auth_dependencies import get_optional_session_user
from backend.app.config import get_media_root
from backend.app.database import SessionLocal, get_db
from backend.app.models.entities import UserRole
from backend.app.services.media import (
    cleanup_stale_temp_files,
    recover_stale_processing_tracks,
)
from backend.app.services.scheduler import start_schedule_service, stop_schedule_service
from backend.app.services.player import player


APP_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    cleanup_stale_temp_files(get_media_root())
    try:
        with SessionLocal() as db:
            recover_stale_processing_tracks(db)
    except SQLAlchemyError:
        pass
    player.configure_from_env()
    scheduler_enabled = os.getenv("SCHEDULER_ENABLED", "true").lower() == "true"
    if scheduler_enabled:
        start_schedule_service()
    yield
    if scheduler_enabled:
        stop_schedule_service()


def session_https_only() -> bool:
    """Send the session cookie only over HTTPS unless explicitly disabled.

    SESSION_HTTPS_ONLY=false lets a classroom LAN deployment over plain HTTP log in.
    """
    configured = os.getenv("SESSION_HTTPS_ONLY", "").strip().lower()
    if configured in {"true", "false"}:
        return configured == "true"
    return os.getenv("APP_ENV") == "production"


app = FastAPI(
    title="AX2 Classroom Jukebox",
    description="AX2 classroom jukebox API",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET", "development-only-change-me"),
    session_cookie="jukebox_session",
    max_age=60 * 60 * 8,
    same_site="lax",
    https_only=session_https_only(),
)
app.include_router(auth_router)
app.include_router(health_router)
app.include_router(media_router)
app.include_router(player_router)
app.include_router(playlists_router)
app.include_router(song_requests_router)
app.include_router(slack_router)
app.include_router(schedules_router)
app.include_router(tracks_router)
app.include_router(users_router)
app.include_router(wish_list_router)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

templates = Jinja2Templates(directory=APP_DIR / "templates")


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # FastAPI otherwise includes the rejected input in the response.
    if request.url.path == "/api/auth/reset-password":
        return JSONResponse(
            {"detail": "이메일과 코드, 새 비밀번호(8~256자)를 확인해 주세요."}, status_code=422
        )
    return await request_validation_exception_handler(request, exc)


@app.get("/", tags=["service"])
async def read_root() -> dict[str, str]:
    """Return a friendly message for people opening the server in a browser."""
    return {"message": "AX2 Classroom Jukebox is running."}


@app.get("/health/live", tags=["health"])
async def health_live() -> dict[str, str]:
    """Report whether the web application process is alive."""
    return {"status": "ok"}


@app.get("/admin", response_class=HTMLResponse, tags=["admin"])
async def admin_dashboard(
    request: Request, db: Session = Depends(get_db)
):
    """Render the administrator dashboard, redirecting unauthenticated browsers to /login."""
    user = get_optional_session_user(request, db)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    if user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="관리자 권한이 필요합니다."
        )
    return templates.TemplateResponse(
        request,
        "admin/dashboard.html",
        {"user": user, "csrf_token": request.session["csrf_token"]},
    )


@app.get("/login", response_class=HTMLResponse, tags=["authentication"])
async def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "login.html")


@app.get("/reset-password", response_class=HTMLResponse, tags=["authentication"])
async def reset_password_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "login.html", {"reset": True}, headers={"Cache-Control": "no-store"}
    )


@app.get("/register", response_class=HTMLResponse, tags=["authentication"])
async def register_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "register.html")


@app.get("/student", response_class=HTMLResponse, tags=["student"])
async def student_dashboard(
    request: Request, db: Session = Depends(get_db)
):
    """Render the song request page. Administrators can request songs here too."""
    user = get_optional_session_user(request, db)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    return templates.TemplateResponse(
        request,
        "student/dashboard.html",
        {"user": user, "csrf_token": request.session["csrf_token"]},
    )
