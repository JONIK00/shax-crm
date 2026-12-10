"""Cookie-сессия администратора: HMAC-подписанное значение на основе SECRET_KEY."""
import hashlib
import hmac

from fastapi import Request

from .config import ADMIN_PASSWORD, SECRET_KEY

COOKIE_NAME = "shax_admin"


def _secret() -> bytes:
    return (SECRET_KEY or ADMIN_PASSWORD or "shax-dev-secret").encode()


def session_value() -> str:
    return hmac.new(_secret(), b"admin-session-v1", hashlib.sha256).hexdigest()


def is_admin(request: Request) -> bool:
    """Проверяет cookie администратора."""
    if not ADMIN_PASSWORD:
        return False
    value = request.cookies.get(COOKIE_NAME, "")
    return bool(value) and hmac.compare_digest(value, session_value())


def password_ok(password: str) -> bool:
    """Сверка пароля (constant-time)."""
    if not ADMIN_PASSWORD:
        return False
    return hmac.compare_digest(password.encode(), ADMIN_PASSWORD.encode())
