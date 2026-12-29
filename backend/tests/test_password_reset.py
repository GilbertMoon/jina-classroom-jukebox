import asyncio
from datetime import timedelta

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.app.main import app
from backend.app.models import ControlAuditLog, User
from backend.app.models.entities import RegistrationStatus, utc_now
from backend.app.security import reset_digest
from backend.tests.test_main import isolated_database, login  # noqa: F401


EMAIL = "student@example.com"
RESET = "/api/auth/reset-password"


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def administrator(admin):
    csrf = await login(admin, "admin@example.com", "admin-password")
    admin.headers["X-CSRF-Token"] = csrf
    response = await admin.get("/api/users/students")
    assert response.headers["cache-control"] == "no-store"
    assert all(set(row) == {"id", "name", "email"} for row in response.json())
    student_id = next(row["id"] for row in response.json() if row["email"] == EMAIL)
    return f"/api/users/{student_id}/password-reset"


def payload(code, email=EMAIL):
    return {"code": code, "email": email, "new_password": "brand-new-password"}


def test_admin_reset_revokes_sessions_and_code_is_single_use():
    async def scenario():
        async with client() as admin, client() as student, client() as other_device, client() as other:
            url = await administrator(admin)
            await login(student, EMAIL, "student-password")
            await login(other_device, EMAIL, "student-password")
            await login(other, "another@example.com", "another-password")
            result = await admin.post(url)
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            code = result.json()["code"]
            assert (await student.get("/api/auth/me")).status_code == 401
            assert (await other_device.get("/student")).status_code == 303
            assert (await other.get("/api/auth/me")).status_code == 200
            assert (await admin.get("/admin")).status_code == 200
            with app.state.testing_session() as db:
                user = db.scalar(select(User).where(User.email == EMAIL))
                assert user.password_hash is None and user.reset_code_digest == reset_digest(code)
                assert code not in str(db.scalars(select(ControlAuditLog.payload)).all())
            for old in ["student-password", "not-a-real-user-password", code]:
                res = await student.post("/api/auth/login", json={"email": EMAIL, "password": old})
                assert res.status_code == 401
            assert (await student.post(RESET, json=payload(code, "another@example.com"))).status_code == 400
            result = await student.post(RESET, json=payload(code.lower().replace("-", ""), EMAIL.upper()))
            assert result.status_code == 200
            assert (await student.get("/api/auth/me")).status_code == 401
            assert (await student.post(RESET, json=payload(code))).status_code == 400
            await login(student, EMAIL, "brand-new-password")
            with app.state.testing_session() as db:
                user = db.scalar(select(User).where(User.email == EMAIL))
                assert user.reset_code_digest is None and user.reset_expires_at is None
                assert user.password_hash != "brand-new-password"
                assert set(db.scalars(select(ControlAuditLog.action))) == {
                    "PASSWORD_RESET_ISSUED", "PASSWORD_RESET_COMPLETED"
                }

    asyncio.run(scenario())


def test_reset_requires_admin_csrf_and_active_approved_student():
    async def scenario():
        async with client() as admin, client() as student:
            url = await administrator(admin)
            assert (await student.post(url)).status_code == 401
            token = await login(student, EMAIL, "student-password")
            assert (await student.get("/api/users/students")).status_code == 403
            assert (await student.post(url, headers={"X-CSRF-Token": token})).status_code == 403
            assert (await admin.post(url, headers={"X-CSRF-Token": ""})).status_code == 403
            admin_id = (await admin.get("/api/auth/me")).json()["id"]
            assert (await admin.post(f"/api/users/{admin_id}/password-reset")).status_code == 404
            for active, status in [(False, RegistrationStatus.APPROVED), (True, RegistrationStatus.PENDING),
                                   (False, RegistrationStatus.REJECTED)]:
                with app.state.testing_session() as db:
                    user = db.scalar(select(User).where(User.email == EMAIL))
                    user.is_active = active
                    user.registration_status = status
                    db.commit()
                assert (await admin.post(url)).status_code == 404
                assert EMAIL not in [row["email"] for row in (await admin.get("/api/users/students")).json()]

    asyncio.run(scenario())


def test_expiration_reissue_and_input_validation():
    async def scenario():
        async with client() as admin, client() as student:
            url = await administrator(admin)
            old = (await admin.post(url)).json()["code"]
            code = (await admin.post(url)).json()["code"]
            assert old != code
            assert (await student.post(RESET, json=payload(old))).status_code == 400
            invalid = await student.post(RESET, json=dict(payload(code), new_password="short"))
            assert invalid.status_code == 422 and code not in invalid.text and "short" not in invalid.text
            assert (await student.post(RESET, json=dict(payload(code), new_password=code))).status_code == 422
            with app.state.testing_session() as db:
                user = db.scalar(select(User).where(User.email == EMAIL))
                user.reset_expires_at = utc_now() - timedelta(seconds=2)
                db.commit()
            assert (await student.post(RESET, json=payload(code))).status_code == 400
            replacement = (await admin.post(url)).json()["code"]
            assert (await student.post(RESET, json=payload(replacement))).status_code == 200
            assert "/reset-password" in (await student.get("/login")).text
            assert "reset-form" in (await student.get("/reset-password")).text

    asyncio.run(scenario())


def test_reset_attempts_are_limited_separately_from_login(monkeypatch):
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "1")

    async def scenario():
        async with client() as student:
            assert (await student.post(RESET, json=payload("invalid"))).status_code == 400
            response = await student.post(RESET, json=payload("invalid"))
            assert response.status_code == 429 and response.headers["Retry-After"]
            await login(student, EMAIL, "student-password")

    asyncio.run(scenario())
