import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from functools import wraps

import bcrypt
from cachetools import TTLCache
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import async_session_maker, get_session
from app.models import User, UserRoleEnum

STAFF_ROLES = {UserRoleEnum.admin, UserRoleEnum.curator}
attempts_by_client = TTLCache(maxsize=20_000, ttl=60)


def utc_now() -> datetime:
    return datetime.now(UTC)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hash_password(password: str) -> str:
    digest = hashlib.sha256(password.encode()).hexdigest().encode()
    return "bcrypt-sha256:" + bcrypt.hashpw(digest, bcrypt.gensalt()).decode()


def check_password(password: str, stored: str) -> bool:
    raw = password.encode()
    if stored.startswith("bcrypt-sha256:"):
        raw = hashlib.sha256(raw).hexdigest().encode()
        stored = stored.removeprefix("bcrypt-sha256:")
    elif stored.startswith(("$2a$", "$2b$", "$2y$")):
        raw = raw[:72]
    else:
        return False
    try:
        return bcrypt.checkpw(raw, stored.encode())
    except ValueError:
        return False


def csrf_token(request: Request) -> str:
    return request.session.setdefault("csrf", secrets.token_urlsafe(32))


async def require_csrf(request: Request):
    expected = request.session.get("csrf")
    submitted = request.headers.get("X-CSRF-Token")
    if submitted is None and request.headers.get("content-type", "").startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    ):
        submitted = (await request.form()).get("csrf")
    if not expected or not isinstance(submitted, str) or not hmac.compare_digest(expected.encode(), submitted.encode()):
        raise HTTPException(403, "Обновите страницу и повторите действие")


def limit_attempts(request: Request, action: str, limit: int = 20):
    client = request.client.host if request.client else "unknown"
    key = (client, action)
    count = attempts_by_client.get(key, 0)
    if count >= limit:
        raise HTTPException(429, "Слишком много попыток. Повторите через минуту.", headers={"Retry-After": "60"})
    attempts_by_client[key] = count + 1


def start_session(request: Request, user: User):
    request.session.clear()
    request.session.update(user_id=user.id, session_version=user.session_version)


async def session_user(request: Request, db: AsyncSession, *, lock: bool = False) -> User | None:
    user_id = request.session.get("user_id")
    if user_id is None:
        return None
    stmt = select(User).where(User.id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    user = await db.scalar(stmt)
    if user and user.is_active and user.session_version == request.session.get("session_version"):
        return user
    return None


async def require_user(request: Request, db: AsyncSession = Depends(get_session)) -> User:
    user = await session_user(request, db)
    if not user:
        raise HTTPException(401, "Войдите в учётную запись")
    if user.email_verified_at is None:
        raise HTTPException(403, "Подтвердите почту")
    return user


async def require_staff(request: Request, db: AsyncSession = Depends(get_session)):
    if request.session.get("is_admin"):
        return
    user = await require_user(request, db)
    if user.role not in STAFF_ROLES:
        raise HTTPException(403, "Доступ только для кураторов и администраторов")


def login_required(view):
    @wraps(view)
    async def wrapper(*args, **kwargs):
        request = kwargs.get("request") or next((arg for arg in args if isinstance(arg, Request)), None)
        if request is None:
            raise HTTPException(401, "Войдите в учётную запись")
        if request.session.get("is_admin"):
            csrf_token(request)
            return await view(*args, **kwargs)
        async with async_session_maker() as db:
            try:
                await require_staff(request, db)
            except HTTPException as exc:
                if exc.status_code == 401 and "text/html" in request.headers.get("accept", ""):
                    return RedirectResponse("/login", status_code=303)
                raise
        csrf_token(request)
        return await view(*args, **kwargs)

    return wrapper
