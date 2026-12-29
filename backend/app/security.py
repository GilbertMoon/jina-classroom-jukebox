import hashlib
import secrets

from pwdlib import PasswordHash


password_hash = PasswordHash.recommended()
DUMMY_PASSWORD_HASH = password_hash.hash("not-a-real-user-password")


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, stored_hash: str | None) -> bool:
    """Verify every attempt, including unknown users, to reduce timing leaks."""
    valid = password_hash.verify(password, stored_hash or DUMMY_PASSWORD_HASH)
    return bool(stored_hash) and valid


def new_reset_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(5))


def reset_digest(code: str) -> str:
    normalized = code.strip().upper().replace("-", "").replace(" ", "")
    return hashlib.sha256(normalized.encode()).hexdigest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)
