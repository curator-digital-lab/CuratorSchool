import hmac
import secrets
from datetime import timedelta
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
    STAFF_ROLES, check_password, csrf_token, hash_password, limit_attempts, require_csrf, session_user, start_session,
    token_digest, utc_now,
)
from app.config import app_settings
from app.db import get_session
from app.models import PasswordChangeNotification, Student, User, UserRoleEnum
from app.services.mail import RESET_TTL, VERIFY_TTL, deliver_requested_link, queue_account_link

accounts_router = APIRouter(tags=["Учётная запись"])
templates = Jinja2Templates(directory="app/templates")
Db = Annotated[AsyncSession, Depends(get_session)]
Email = Annotated[str, Form(max_length=255)]
PASSWORD_MIN_LENGTH = 6
Password = Annotated[str, Form(min_length=PASSWORD_MIN_LENGTH, max_length=256)]
Token = Annotated[str, Form(min_length=43, max_length=43)]
INVALID_RESET_LINK = "Ссылка уже использована или недействительна. Запросите новую."
MAIL_INTERVAL = timedelta(minutes=1)
CSRF = [Depends(require_csrf)]
DUMMY_PASSWORD_HASH = "$2b$12$LQv3c1yqBWVHxkd0LHAkCO6GFIqhbyC6z1mGvU5vM7hpmqcGNG0iO"


def redirect(url: str):
    return RedirectResponse(url, status_code=303)


def account_page(request: Request, page: str, *, status: int = 200, **context):
    return templates.TemplateResponse(
        request,
        "account.html",
        {
            "page": page,
            "csrf": csrf_token(request),
            "telegram_available": app_settings.telegram_available,
            "telegram_login_available": app_settings.telegram_login_available,
            "password_min_length": PASSWORD_MIN_LENGTH,
            **context,
        },
        status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def normalize_email(email: str) -> str | None:
    try:
        address = validate_email(email.strip(), check_deliverability=False, allow_smtputf8=False)
    except EmailNotValidError:
        return None
    return address.ascii_email.lower()


def landing(user: User):
    if user.email_verified_at is None:
        return redirect("/account/pending")
    return redirect("/directions" if user.role in STAFF_ROLES else "/account")


def clear_reset(user: User):
    user.password_reset_digest = None
    user.password_reset_deadline = None
    user.telegram_reset_digest = None
    user.telegram_reset_deadline = None
    user.password_reset_token = None
    user.password_reset_expires = None


def new_telegram_reset(user: User) -> str:
    token = secrets.token_urlsafe(32)
    user.telegram_reset_deadline = utc_now() + RESET_TTL
    user.telegram_reset_digest = token_digest(token)
    return token


async def issue_verification(db: AsyncSession, user: User) -> bool:
    await queue_account_link(db, user, "verify")
    return await deliver_requested_link(user.id, "verify")


def needs_verification_mail(user: User) -> bool:
    return not user.email_verified_at and (
        not user.email_verification_digest or not user.email_verification_sent_at
        or user.email_verification_sent_at + VERIFY_TTL <= utc_now()
    )


@accounts_router.get("/login", name="auth.login")
async def get_login(request: Request):
    return account_page(request, "login")


@accounts_router.post("/login", name="auth.login_post", dependencies=CSRF)
async def login(
    request: Request,
    db: Db,
    email: Annotated[str, Form(max_length=255)] = "",
    password: Annotated[str, Form(max_length=256)] = "",
    token: Annotated[str, Form(max_length=1024)] = "",
):
    limit_attempts(request, "login")
    if token:
        if app_settings.ADMIN_TOKEN and hmac.compare_digest(token.encode(), app_settings.ADMIN_TOKEN.encode()):
            request.session.clear()
            request.session["is_admin"] = True
            return redirect("/directions")
        return account_page(request, "login", error="Неверный токен", status=401)

    address = normalize_email(email)
    user = await db.scalar(select(User).where(func.lower(User.email) == address)) if address else None
    valid = await run_in_threadpool(check_password, password, user.password_hash if user else DUMMY_PASSWORD_HASH)
    if not user or not user.is_active or not valid:
        return account_page(request, "login", error="Неверная почта или пароль", status=401)
    start_session(request, user)
    if needs_verification_mail(user):
        user = await session_user(request, db, lock=True)
        if not user:
            request.session.clear()
            return redirect("/login")
        if needs_verification_mail(user) and not await issue_verification(db, user):
            return redirect("/account/pending?mail=failed")
    return landing(user)


@accounts_router.post("/logout", name="auth.logout", dependencies=CSRF)
async def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@accounts_router.get("/register")
async def registration_page(request: Request):
    return account_page(request, "register")


@accounts_router.post("/register", dependencies=CSRF)
async def register(request: Request, db: Db, email: Email, password: Password, full_name: Annotated[str, Form(max_length=255)]):
    limit_attempts(request, "register", 10)
    address = normalize_email(email)
    name = " ".join(full_name.split())
    if not address or not name or not name.isprintable():
        return account_page(request, "register", error="Проверьте имя и адрес почты", status=400)
    user = User(
        email=address, password_hash=await run_in_threadpool(hash_password, password), role=UserRoleEnum.student,
        student=Student(full_name=name),
    )
    db.add(user)
    try:
        sent = await issue_verification(db, user)
    except IntegrityError:
        await db.rollback()
        return account_page(request, "register", error="Не удалось зарегистрироваться. Если у вас уже есть аккаунт, войдите.", status=409)
    start_session(request, user)
    return redirect("/account/pending" if sent else "/account/pending?mail=failed")


@accounts_router.get("/account/pending")
async def pending(request: Request, db: Db):
    user = await session_user(request, db)
    if not user:
        return redirect("/login")
    if user.email_verified_at:
        return landing(user)
    error = "Почтовый сервер пока не принял письмо. Попробуем отправить его ещё раз автоматически." if request.query_params.get("mail") == "failed" else None
    return account_page(request, "pending", email=user.email, error=error)


@accounts_router.post("/account/verification/resend", dependencies=CSRF)
async def resend(request: Request, db: Db):
    limit_attempts(request, "verification-mail")
    user = await session_user(request, db, lock=True)
    if not user or user.email_verified_at:
        return redirect("/account/pending")
    if user.email_verification_sent_at and utc_now() - user.email_verification_sent_at < MAIL_INTERVAL:
        return account_page(request, "pending", email=user.email, error="Повторите отправку через минуту", status=429)
    sent = await issue_verification(db, user)
    if not sent:
        return redirect("/account/pending?mail=failed")
    return account_page(request, "pending", email=user.email, message="Письмо отправлено")


@accounts_router.post("/account/verification/email", dependencies=CSRF)
async def correct_email(request: Request, db: Db, email: Email):
    limit_attempts(request, "verification-mail")
    user = await session_user(request, db, lock=True)
    if not user or user.email_verified_at:
        return redirect("/account/pending")
    address = normalize_email(email)
    if not address or address == user.email.lower():
        return account_page(request, "pending", email=user.email, error="Укажите другой корректный адрес", status=400)
    previous = user.email
    user.email = address
    clear_reset(user)
    try:
        sent = await issue_verification(db, user)
    except IntegrityError:
        await db.rollback()
        return account_page(request, "pending", email=previous, error="Этот адрес уже используется", status=409)
    return redirect("/account/pending" if sent else "/account/pending?mail=failed")


@accounts_router.get("/account/verify")
async def verify_page(request: Request):
    return account_page(request, "verify")


@accounts_router.post("/account/verify", dependencies=CSRF)
async def verify(request: Request, db: Db, token: Token):
    limit_attempts(request, "verify")
    user = await db.scalar(select(User).where(User.email_verification_digest == token_digest(token)).with_for_update())
    if (
        not user or not user.is_active or user.email_verified_at or not user.email_verification_sent_at
        or utc_now() >= user.email_verification_sent_at + VERIFY_TTL
    ):
        return account_page(request, "verify", error="Ссылка недействительна. Запросите новое письмо.", status=400)
    user.email_verified_at = utc_now()
    user.email_verification_digest = None
    await db.commit()
    if request.session.get("user_id") == user.id and request.session.get("session_version") == user.session_version:
        return landing(user)
    return account_page(request, "verify_done")


@accounts_router.get("/account/password/forgot")
async def forgot_page(request: Request):
    return account_page(request, "forgot")


@accounts_router.post("/account/password/forgot", dependencies=CSRF)
async def forgot(request: Request, db: Db, background: BackgroundTasks, email: Email):
    limit_attempts(request, "forgot")
    address = normalize_email(email)
    user = await db.scalar(select(User).where(func.lower(User.email) == address).with_for_update()) if address else None
    now = utc_now()
    if user and user.is_active and user.email_verified_at and (
        not user.password_reset_requested_at or now - user.password_reset_requested_at >= MAIL_INTERVAL
    ):
        await queue_account_link(db, user, "reset")
        background.add_task(deliver_requested_link, user.id, "reset")
    return account_page(request, "forgot", message="Если адрес подтверждён, на него придёт письмо для восстановления.")


@accounts_router.get("/account/password/reset")
async def reset_page(request: Request):
    return account_page(request, "reset")


def active_reset(token: str):
    digest = token_digest(token)
    return select(User).where(
        or_(and_(User.password_reset_digest == digest, User.password_reset_deadline > func.clock_timestamp()),
            and_(User.telegram_reset_digest == digest, User.telegram_reset_deadline > func.clock_timestamp())),
        User.is_active.is_(True),
        User.email_verified_at.is_not(None),
    )


@accounts_router.post("/account/password/reset/check", dependencies=CSRF, status_code=204)
async def check_reset_link(request: Request, db: Db, token: Token):
    limit_attempts(request, "reset-check")
    if await db.scalar(active_reset(token).with_only_columns(User.id)) is None:
        raise HTTPException(400, INVALID_RESET_LINK)
    return Response(status_code=204)


@accounts_router.post("/account/password/reset", dependencies=CSRF)
async def reset_password(request: Request, db: Db, token: Token, password: Password):
    limit_attempts(request, "reset")
    user = await db.scalar(active_reset(token).with_for_update())
    if not user:
        return account_page(request, "forgot", error=INVALID_RESET_LINK, status=400)
    deadline = user.password_reset_deadline if user.password_reset_digest == token_digest(token) else user.telegram_reset_deadline
    if deadline <= utc_now():
        return account_page(request, "forgot", error=INVALID_RESET_LINK, status=400)
    user.password_hash = await run_in_threadpool(hash_password, password)
    user.session_version += 1
    clear_reset(user)
    db.add(PasswordChangeNotification(email=user.email))
    await db.commit()
    request.session.clear()
    return account_page(request, "login", message="Пароль изменён. Войдите с новым паролем.")
