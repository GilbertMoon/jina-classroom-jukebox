"""Reset a user's password.

Usage:
    python -m scripts.set_password admin@jukebox.local
    NEW_PASSWORD='...' python -m scripts.set_password admin@jukebox.local
"""

from getpass import getpass
import os
import sys

from sqlalchemy import func, select

from backend.app.database import SessionLocal
from backend.app.models import User
from backend.app.security import hash_password

MIN_LENGTH = 8


def main() -> int:
    if len(sys.argv) != 2:
        print("사용법: python -m scripts.set_password <이메일>", file=sys.stderr)
        return 2
    email = sys.argv[1].strip().lower()

    password = os.getenv("NEW_PASSWORD")
    if password is None:
        password = getpass("새 비밀번호: ")
        if password != getpass("새 비밀번호 확인: "):
            print("두 비밀번호가 다릅니다.", file=sys.stderr)
            return 1
    if len(password) < MIN_LENGTH:
        print(f"비밀번호는 {MIN_LENGTH}자 이상이어야 합니다.", file=sys.stderr)
        return 1

    with SessionLocal() as session:
        user = session.scalar(select(User).where(func.lower(User.email) == email).with_for_update())
        if user is None:
            print(f"계정을 찾을 수 없습니다: {email}", file=sys.stderr)
            return 1
        user.password_hash = hash_password(password)
        user.reset_code_digest = None
        user.reset_expires_at = None
        user.session_version += 1
        user.is_active = True
        session.commit()
    print(f"{email} 계정의 비밀번호를 변경했습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
