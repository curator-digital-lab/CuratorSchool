import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from typing import Annotated, Literal
from urllib.error import URLError
from urllib.request import Request as BotRequest, urlopen

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.auth import check_password, limit_attempts, session_user, start_session, token_digest, utc_now
from app.config import app_settings as settings
from app.models import TelegramChallenge, User
from app.routes.accounts import CSRF, Db, account_page, landing, new_telegram_reset, redirect

telegram_router = APIRouter(prefix="/account/telegram", tags=["Telegram"])
Purpose = Literal["link", "login", "reset"]
PURPOSE_LABELS = {"link": "привязка Telegram", "login": "вход на сайт", "reset": "восстановление пароля"}


class TelegramSender(BaseModel):
    id: int
    is_bot: bool


class TelegramChat(BaseModel):
    id: int
    type: str


class TelegramMessage(BaseModel):
    sender: TelegramSender | None = Field(default=None, alias="from")
    chat: TelegramChat
    text: str = ""


class TelegramUpdate(BaseModel):
    message: TelegramMessage | None = None


def challenge_code(token: str, telegram_id: int) -> str:
    data = f"telegram:{token}:{telegram_id}".encode()
    return hmac.new(settings.SECRET_KEY.encode(), data, hashlib.sha256).hexdigest()[:20]


def send_bot_message(telegram_id: int, text: str):
    body = json.dumps({"chat_id": telegram_id, "text": text}).encode()
    request = BotRequest(
        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=8) as response:
        if not json.load(response).get("ok"):
            raise OSError("Telegram did not accept the message")


def challenge_page(request: Request, token: str, purpose: str, **context):
    link = f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={token}"
    return account_page(request, "telegram", bot_link=link, purpose=PURPOSE_LABELS[purpose], **context)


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


@telegram_router.post("/webhook", include_in_schema=False)
async def webhook(request: Request, db: Db):
    incoming = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not settings.telegram_available or not hmac.compare_digest(incoming.encode(), settings.TELEGRAM_WEBHOOK_SECRET.encode()):
        raise HTTPException(403)
    try:
        message = TelegramUpdate.model_validate(await request.json()).message
    except (ValueError, ValidationError):
        raise HTTPException(400, "Некорректное обновление Telegram") from None
    if (
        not message or not message.sender or message.sender.is_bot or message.chat.type != "private"
        or message.chat.id != message.sender.id or not 0 < message.sender.id < 2**52
    ):
        return {"ok": True}
    match = re.fullmatch(r"/start(?:@[A-Za-z0-9_]+)? ([A-Za-z0-9_-]{43})", message.text)
    if not match:
        return {"ok": True}
    token = match[1]
    challenge = await db.scalar(
        select(TelegramChallenge).where(TelegramChallenge.digest == token_digest(token)).with_for_update()
    )
    telegram_id = message.sender.id
    if not challenge or challenge.expires_at <= utc_now() or challenge.telegram_id not in (None, telegram_id):
        return {"ok": True}
    challenge.telegram_id = telegram_id
    purpose = challenge.purpose
    await db.commit()
    code = challenge_code(token, telegram_id)
    try:
        await run_in_threadpool(
            send_bot_message,
            telegram_id,
            f"Школа кураторов: {PURPOSE_LABELS[purpose]}.\n"
            f"Код: {code}\nВведите код на странице, с которой открыли бота. Никому его не сообщайте.",
        )
    except (URLError, OSError, ValueError):
        raise HTTPException(503, "Не удалось отправить код") from None
    return {"ok": True}


@telegram_router.post("/complete", dependencies=CSRF)
async def complete(request: Request, db: Db, code: Annotated[str, Form(max_length=100)]):
    limit_attempts(request, "telegram-complete")
    token = request.session.get("telegram_challenge")
    if not token:
        raise HTTPException(400, "Начните подтверждение Telegram заново")
    challenge = await db.scalar(
        select(TelegramChallenge).where(TelegramChallenge.digest == token_digest(token)).with_for_update()
    )
    if not challenge or challenge.expires_at <= utc_now():
        raise HTTPException(400, "Время подтверждения истекло")
    telegram_id = challenge.telegram_id
    if telegram_id is None or not hmac.compare_digest(
        challenge_code(token, telegram_id).encode(), code.strip().lower().encode()
    ):
        return challenge_page(request, token, challenge.purpose, error="Проверьте код из бота", status=400)

    if challenge.purpose == "link":
        user = await session_user(request, db, lock=True)
        if (
            not user or not user.email_verified_at or user.id != challenge.user_id
            or user.session_version != challenge.session_version or user.telegram_id is not None
        ):
            raise HTTPException(403, "Начните привязку из личного кабинета заново")
        user.telegram_id = telegram_id
    else:
        user = await db.scalar(select(User).where(User.telegram_id == telegram_id).with_for_update())
        if not user or not user.is_active or not user.email_verified_at:
            await db.delete(challenge)
            await db.commit()
            request.session.pop("telegram_challenge", None)
            return account_page(request, "login", error="Для этого Telegram нет доступной привязанной учётной записи", status=403)

    purpose = challenge.purpose
    await db.delete(challenge)
    reset_token = new_telegram_reset(user) if purpose == "reset" else None
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return challenge_page(request, token, purpose, error="Этот Telegram уже привязан к другой учётной записи", status=409)

    request.session.pop("telegram_challenge", None)
    if reset_token:
        return account_page(request, "reset", link_token=reset_token)
    if purpose == "login":
        start_session(request, user)
        return landing(user)
    return redirect("/account")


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
