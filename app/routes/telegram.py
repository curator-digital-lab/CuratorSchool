import hmac
import secrets
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.auth import check_password, limit_attempts, session_user, start_session, token_digest, utc_now
from app.config import app_settings as settings
from app.models import TelegramChallenge, User
from app.routes.accounts import CSRF, Db, account_page, landing, new_telegram_reset, redirect
from app.services.mail import public_url
from app.services.telegram import (
    PURPOSE_LABELS, TelegramAPIError, TelegramUpdate, challenge_code, process_update, telegram_can_receive,
)
from app.services.telegram_login import CALLBACK_PATH, TelegramLoginError, authorization_url, exchange_identity

telegram_router = APIRouter(prefix="/account/telegram", tags=["Telegram"])
Purpose = Literal["link", "reset"]
LOGIN_SESSION_KEY = "telegram_oauth"
MAX_CODE_ATTEMPTS = 5


def challenge_page(request: Request, token: str, purpose: str, **context):
    link = f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={token}"
    return account_page(
        request, "telegram", bot_link=link, purpose=PURPOSE_LABELS[purpose], telegram_purpose=purpose,
        challenge_digest=token_digest(token) if purpose == "link" else None, **context,
    )


@telegram_router.post("/start", dependencies=CSRF)
async def start(request: Request, db: Db, purpose: Annotated[Purpose, Form()]):
    limit_attempts(request, "telegram-start")
    if not settings.telegram_available:
        raise HTTPException(503, "Telegram временно недоступен")
    user = await session_user(request, db) if purpose == "link" else None
    if purpose == "link" and (not user or not user.email_verified_at):
        raise HTTPException(403, "Войдите и подтвердите почту")
    if user and user.telegram_id is not None:
        raise HTTPException(409, "Telegram уже привязан")

    now = utc_now()
    await db.execute(delete(TelegramChallenge).where(TelegramChallenge.expires_at <= now))
    previous = request.session.get("telegram_challenge")
    if previous:
        await db.execute(delete(TelegramChallenge).where(TelegramChallenge.digest == token_digest(previous)))
    token = secrets.token_urlsafe(32)
    db.add(TelegramChallenge(
        digest=token_digest(token), purpose=purpose, user_id=user.id if user else None,
        session_version=user.session_version if user else None, expires_at=now + timedelta(minutes=10),
    ))
    await db.commit()
    request.session["telegram_challenge"] = token
    return challenge_page(request, token, purpose)


async def pending_link(request: Request, db: Db, challenge: str, *, lock: bool = False):
    if not settings.telegram_available:
        raise HTTPException(503, "Telegram временно недоступен")
    token = request.session.get("telegram_challenge")
    if not token or token_digest(token) != challenge:
        raise HTTPException(410, "Запрос больше не действует. Начните привязку заново из личного кабинета.")
    stmt = select(TelegramChallenge).where(TelegramChallenge.digest == challenge, TelegramChallenge.purpose == "link")
    pending = await db.scalar(stmt.with_for_update() if lock else stmt)
    if not pending or pending.expires_at <= utc_now():
        raise HTTPException(410, "Время привязки истекло. Начните привязку заново из личного кабинета.")
    user = await session_user(request, db, lock=lock)
    if (
        not user or not user.email_verified_at or user.id != pending.user_id
        or user.session_version != pending.session_version or user.telegram_id is not None
    ):
        raise HTTPException(403, "Начните привязку из личного кабинета заново.")
    return pending, user


@telegram_router.get("/link/status", include_in_schema=False)
async def link_status(request: Request, db: Db, challenge: str):
    pending, _user = await pending_link(request, db, challenge)
    return {"account": pending.telegram_label, "bot_ready": telegram_can_receive()}


@telegram_router.post("/link", dependencies=CSRF, status_code=204, include_in_schema=False)
async def link_confirmation(request: Request, db: Db, challenge: Annotated[str, Form()]):
    limit_attempts(request, "telegram-link")
    pending, user = await pending_link(request, db, challenge, lock=True)
    if not pending.telegram_label or pending.telegram_id is None:
        raise HTTPException(409, "Сначала нажмите «Запустить» в Telegram.")
    user.telegram_id = pending.telegram_id
    await db.delete(pending)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Этот Telegram уже привязан к другой учётной записи.") from None
    request.session.pop("telegram_challenge", None)
    return Response(status_code=204)


def login_callback_url() -> str:
    if not settings.telegram_login_available:
        raise HTTPException(503, "Вход через Telegram временно недоступен.")
    try:
        return public_url(CALLBACK_PATH)
    except ValueError:
        raise HTTPException(503, "Адрес для входа через Telegram настроен неверно.") from None


@telegram_router.post("/login", dependencies=CSRF, include_in_schema=False)
async def start_login(request: Request):
    limit_attempts(request, "telegram-login")
    callback = login_callback_url()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    request.session[LOGIN_SESSION_KEY] = {
        "state": state, "verifier": verifier, "callback": callback,
        "expires": int((utc_now() + timedelta(minutes=5)).timestamp()),
    }
    return redirect(authorization_url(callback, state, verifier))


@telegram_router.get("/login/callback", include_in_schema=False)
async def finish_login(
    request: Request,
    db: Db,
    state: Annotated[str, Query(max_length=128)] = "",
    code: Annotated[str, Query(max_length=2048)] = "",
    error: Annotated[str, Query(max_length=128)] = "",
):
    limit_attempts(request, "telegram-login-callback")
    callback = login_callback_url()
    attempt = request.session.get(LOGIN_SESSION_KEY)
    if (
        not attempt or not hmac.compare_digest(attempt["state"].encode(), state.encode())
        or utc_now().timestamp() >= attempt["expires"] or attempt["callback"] != callback
    ):
        return account_page(request, "login", status=400, error="Запрос входа устарел. Начните вход через Telegram заново.")
    request.session.pop(LOGIN_SESSION_KEY)
    if error or not code:
        return account_page(request, "login", status=400, error="Вход через Telegram отменён или не подтверждён.")

    try:
        telegram_id = await run_in_threadpool(exchange_identity, code, callback, attempt["verifier"])
    except TelegramLoginError as exc:
        return account_page(request, "login", status=400, error=str(exc))
    user = await db.scalar(select(User).where(
        User.telegram_id == telegram_id, User.is_active.is_(True), User.email_verified_at.is_not(None),
    ))
    if not user:
        return account_page(
            request, "login", status=403,
            error="Для этого Telegram нет действующей привязки. Войдите с паролем и проверьте настройки в личном кабинете.",
        )
    start_session(request, user)
    response = landing(user)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@telegram_router.post("/webhook", include_in_schema=False)
async def webhook(request: Request, db: Db):
    incoming = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if (
        settings.TELEGRAM_TRANSPORT != "webhook" or not settings.telegram_available
        or not hmac.compare_digest(incoming.encode(), settings.TELEGRAM_WEBHOOK_SECRET.encode())
    ):
        raise HTTPException(403)
    try:
        update = TelegramUpdate.model_validate(await request.json())
    except (ValueError, ValidationError):
        raise HTTPException(400, "Некорректное обновление Telegram") from None
    try:
        await process_update(db, update)
    except TelegramAPIError:
        raise HTTPException(503, "Не удалось отправить сообщение в Telegram") from None
    return {"ok": True}


@telegram_router.post("/complete", dependencies=CSRF)
async def complete(request: Request, db: Db, code: Annotated[str, Form(max_length=6, pattern=r"^[0-9]{6}$")]):
    limit_attempts(request, "telegram-complete")
    if not settings.telegram_available:
        raise HTTPException(503, "Telegram временно недоступен")
    token = request.session.get("telegram_challenge")
    if not token:
        raise HTTPException(400, "Начните подтверждение Telegram заново")
    challenge = await db.scalar(
        select(TelegramChallenge).where(TelegramChallenge.digest == token_digest(token)).with_for_update()
    )
    if not challenge or challenge.expires_at <= utc_now():
        raise HTTPException(400, "Время подтверждения истекло")
    if challenge.purpose != "reset":
        raise HTTPException(400, "Начните нужное действие заново со страницы сайта.")
    telegram_id = challenge.telegram_id
    if telegram_id is None:
        return challenge_page(request, token, challenge.purpose, error="Сначала запустите бота и получите код.", status=400)
    if not hmac.compare_digest(challenge_code(token, telegram_id), code):
        challenge.invalid_code_attempts += 1
        if challenge.invalid_code_attempts >= MAX_CODE_ATTEMPTS:
            await db.delete(challenge)
            await db.commit()
            request.session.pop("telegram_challenge", None)
            return account_page(
                request, "forgot", status=429, error="Слишком много неверных кодов. Запросите новый код через Telegram.",
            )
        await db.commit()
        return challenge_page(request, token, challenge.purpose, error="Проверьте код из бота", status=400)

    user = await db.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
    if (
        not user or not user.is_active or not user.email_verified_at
        or user.id != challenge.user_id or user.session_version != challenge.session_version
    ):
        await db.delete(challenge)
        await db.commit()
        request.session.pop("telegram_challenge", None)
        return account_page(
            request, "login", status=403,
            error="Действующая привязка Telegram не найдена. Начните подтверждение заново.",
        )

    await db.delete(challenge)
    reset_token = new_telegram_reset(user)
    await db.commit()

    request.session.pop("telegram_challenge", None)
    return account_page(request, "reset", link_token=reset_token)


@telegram_router.post("/unlink", dependencies=CSRF)
async def unlink(request: Request, db: Db, password: Annotated[str, Form(max_length=256)]):
    limit_attempts(request, "telegram-unlink")
    user = await session_user(request, db, lock=True)
    if not user or not user.email_verified_at or user.telegram_id is None:
        raise HTTPException(403, "Нет активной привязки Telegram")
    if not await run_in_threadpool(check_password, password, user.password_hash):
        request.session["account_error"] = "Неверный текущий пароль"
        return redirect("/account")
    user.telegram_id = None
    user.telegram_reset_digest = None
    user.telegram_reset_deadline = None
    user.session_version += 1
    await db.commit()
    start_session(request, user)
    return redirect("/account")
