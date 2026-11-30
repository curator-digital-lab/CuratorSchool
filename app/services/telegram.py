import asyncio
import hashlib
import hmac
import json
import logging
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, urlopen

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import token_digest, utc_now
from app.config import app_settings as settings
from app.db import async_session_maker
from app.models import TelegramChallenge, User

logger = logging.getLogger("uvicorn.error.telegram")
PURPOSE_LABELS = {"link": "привязка Telegram", "reset": "восстановление пароля"}
polling_connected = False


def telegram_can_receive() -> bool:
    return settings.TELEGRAM_TRANSPORT == "webhook" or polling_connected


class TelegramAPIError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def bot_api(method: str, *, request_timeout: int = 10, **payload):
    request = Request(
        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=request_timeout) as response:
            reply = json.load(response)
    except HTTPError as exc:
        raise TelegramAPIError(f"Telegram Bot API: {method}, HTTP {exc.code}", exc.code) from None
    except (URLError, OSError, ValueError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        reason_type = type(reason).__name__
        raise TelegramAPIError(f"Telegram Bot API: {method}, ошибка соединения или ответа ({reason_type})") from None
    if not isinstance(reply, dict) or reply.get("ok") is not True or "result" not in reply:
        raise TelegramAPIError(f"Telegram Bot API отклонил {method}")
    return reply["result"]


class TelegramSender(BaseModel):
    id: int
    is_bot: bool
    first_name: str = ""
    last_name: str | None = None
    username: str | None = None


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
    data = f"telegram-recovery:{token}:{telegram_id}".encode()
    digest = hmac.new(settings.SECRET_KEY.encode(), data, hashlib.sha256).digest()
    return f"{int.from_bytes(digest, 'big') % 1_000_000:06d}"


async def process_update(db: AsyncSession, update: TelegramUpdate):
    message = update.message
    if (
        not message or not message.sender or message.sender.is_bot or message.chat.type != "private"
        or message.chat.id != message.sender.id or not 0 < message.sender.id < 2**52
    ):
        return
    match = re.fullmatch(r"/start(?:@[A-Za-z0-9_]+)? ([A-Za-z0-9_-]{43})", message.text)
    if not match:
        return
    token = match[1]
    challenge = await db.scalar(
        select(TelegramChallenge).where(TelegramChallenge.digest == token_digest(token)).with_for_update()
    )
    telegram_id = message.sender.id
    if (
        not challenge or challenge.purpose not in PURPOSE_LABELS or challenge.expires_at <= utc_now()
        or challenge.telegram_id not in (None, telegram_id)
    ):
        return
    if challenge.telegram_id is None and challenge.purpose != "link":
        user = await db.scalar(select(User).where(
            User.telegram_id == telegram_id, User.is_active.is_(True), User.email_verified_at.is_not(None),
        ))
        if user:
            challenge.user_id = user.id
            challenge.session_version = user.session_version
    purpose = challenge.purpose
    challenge.telegram_id = telegram_id
    if purpose == "link" and challenge.telegram_label is None:
        sender = message.sender
        name = " ".join(f"{sender.first_name} {sender.last_name or ''}".split())[:160]
        username = f"@{sender.username}" if re.fullmatch(r"[A-Za-z0-9_]{5,32}", sender.username or "") else ""
        challenge.telegram_label = " · ".join(filter(None, (name, username, f"ID {telegram_id}")))
    await db.commit()
    if purpose == "link":
        text = "Вернитесь на открытую страницу привязки, проверьте аккаунт и нажмите «Подтвердить привязку»."
    else:
        code = challenge_code(token, telegram_id)
        text = (f"Школа кураторов: {PURPOSE_LABELS[purpose]}.\n"
                f"Код: {code}\nВведите код на странице, с которой открыли бота. Никому его не сообщайте.")
    try:
        await run_in_threadpool(
            bot_api, "sendMessage", chat_id=telegram_id, text=text,
        )
    except TelegramAPIError as exc:
        if exc.status_code not in (400, 403):
            raise
        logger.warning("Telegram не принял сообщение подтверждения (HTTP %s).", exc.status_code)


async def telegram_polling_worker():
    global polling_connected
    polling_connected = False
    ready = False
    offset = 0
    while True:
        try:
            if not ready:
                bot = await run_in_threadpool(bot_api, "getMe")
                if (bot.get("username") or "").casefold() != settings.TELEGRAM_BOT_USERNAME.casefold():
                    logger.error("Локальный Telegram остановлен. Токен относится к другому боту.")
                    return
                info = await run_in_threadpool(bot_api, "getWebhookInfo")
                if info.get("url"):
                    logger.error("Локальный Telegram остановлен. У бота уже есть webhook.")
                    return
                ready = True
            updates = await run_in_threadpool(
                bot_api, "getUpdates", offset=offset, timeout=0, allowed_updates=["message"],
            )
            if not polling_connected:
                logger.info("Локальный Telegram принимает сообщения для @%s.", settings.TELEGRAM_BOT_USERNAME)
                polling_connected = True
            for item in updates:
                update_id = item.get("update_id") if isinstance(item, dict) else None
                if not isinstance(update_id, int):
                    raise TelegramAPIError("Telegram вернул обновление без идентификатора")
                try:
                    update = TelegramUpdate.model_validate(item)
                except ValidationError:
                    logger.warning("Telegram вернул обновление в неизвестном формате.")
                else:
                    async with async_session_maker() as db:
                        await process_update(db, update)
                offset = update_id + 1
            if not updates:
                await asyncio.sleep(2)
        except TelegramAPIError as exc:
            polling_connected = False
            if exc.status_code in (401, 404, 409):
                logger.error("Локальный Telegram остановлен. %s", exc)
                return
            logger.warning("%s. Повтор через 5 секунд.", exc)
            await asyncio.sleep(5)
        except SQLAlchemyError as exc:
            polling_connected = False
            logger.warning("Ошибка локальной базы при обработке Telegram (%s). Повтор через 5 секунд.", type(exc).__name__)
            await asyncio.sleep(5)
