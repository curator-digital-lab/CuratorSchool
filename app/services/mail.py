import asyncio
import base64
import hmac
import logging
import secrets
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from html import escape
from typing import Literal
from urllib.parse import urlsplit

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import token_digest, utc_now
from app.config import app_settings as settings
from app.db import async_session_maker
from app.models import AccountLinkMail, PasswordChangeNotification, User

logger = logging.getLogger(__name__)
VERIFY_TTL = timedelta(hours=24)
RESET_TTL = timedelta(minutes=30)
MailPurpose = Literal["verify", "reset"]


def public_url(path: str) -> str:
    base = settings.PUBLIC_BASE_URL.rstrip("/")
    parts = urlsplit(base)
    if (
        not parts.hostname or parts.scheme not in {"http", "https"} or parts.username
        or parts.password or parts.path or parts.query or parts.fragment
    ):
        raise ValueError("PUBLIC_BASE_URL должен содержать адрес сайта без пути")
    if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Для PUBLIC_BASE_URL требуется HTTPS")
    return base + path


def send_mail(recipient: str, subject: str, body: str, button: tuple[str, str] | None = None):
    if not settings.SMTP_HOST or not settings.MAIL_FROM:
        raise ValueError("SMTP не настроен")
    message = EmailMessage()
    message["From"] = settings.MAIL_FROM
    message["To"] = recipient
    message["Subject"] = subject
    if button:
        label, url = button
        message.set_content(f"{body}\n\n{label}\n{url}")
        message.add_alternative(
            f'<p>{escape(body)}</p><p><a href="{escape(url)}" '
            'style="display:inline-block;padding:12px 18px;border-radius:6px;background:#0f766e;color:#fff">'
            f'{escape(label)}</a></p>',
            subtype="html",
        )
    else:
        message.set_content(body)
    context = ssl.create_default_context()
    if settings.SMTP_SECURITY == "ssl":
        server = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=8, context=context)
    else:
        server = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=8)
    with server:
        if settings.SMTP_SECURITY == "starttls":
            server.starttls(context=context)
        if settings.SMTP_USERNAME:
            server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        server.send_message(message)


async def deliver_mail(recipient: str, subject: str, body: str, button: tuple[str, str] | None = None) -> bool:
    try:
        await run_in_threadpool(send_mail, recipient, subject, body, button)
    except (OSError, ValueError) as exc:
        logger.warning("Не удалось отправить письмо (%s)", type(exc).__name__)
        return False
    return True


def link_token(job: AccountLinkMail) -> str:
    # Хранение очереди само по себе не даёт доступа к ссылкам.
    data = f"account-mail:{job.user_id}:{job.purpose}:{job.nonce}".encode()
    signature = hmac.digest(settings.SECRET_KEY.encode(), data, "sha256")
    return base64.urlsafe_b64encode(signature).rstrip(b"=").decode()


async def queue_account_link(db: AsyncSession, user: User, purpose: MailPurpose):
    await db.flush()
    job = await db.get(AccountLinkMail, (user.id, purpose), with_for_update=True)
    if job is None:
        job = AccountLinkMail(user_id=user.id, purpose=purpose)
        db.add(job)
    now = utc_now()
    job.nonce = secrets.token_urlsafe(32)
    job.next_attempt_at = now
    digest = token_digest(link_token(job))
    if purpose == "verify":
        user.email_verification_digest = digest
        user.email_verification_sent_at = now
    else:
        user.password_reset_digest = digest
        user.password_reset_deadline = now + RESET_TTL
        user.password_reset_requested_at = now
    await db.commit()


async def send_next_account_link(db: AsyncSession, user_id: int | None = None, purpose: MailPurpose | None = None):
    stmt = (select(AccountLinkMail, User).join(User)
            .where(AccountLinkMail.next_attempt_at <= utc_now())
            .order_by(AccountLinkMail.next_attempt_at).limit(1)
            .with_for_update(of=AccountLinkMail, skip_locked=True)
            .execution_options(populate_existing=True))
    if user_id is not None:
        stmt = stmt.where(AccountLinkMail.user_id == user_id, AccountLinkMail.purpose == purpose)
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return None
    job, user = row
    token = link_token(job)
    if job.purpose == "verify":
        valid = (not user.email_verified_at and user.email_verification_digest == token_digest(token)
                 and user.email_verification_sent_at and user.email_verification_sent_at + VERIFY_TTL > utc_now())
        subject = "Подтверждение почты"
        body = "Подтвердите почту для доступа к Школе кураторов. Ссылка действует 24 часа."
        button = ("Подтвердить почту", "/account/verify#")
    else:
        valid = (user.email_verified_at and user.password_reset_digest == token_digest(token)
                 and user.password_reset_deadline and user.password_reset_deadline > utc_now())
        subject = "Восстановление пароля"
        body = "Задайте новый пароль. Одноразовая ссылка действует 30 минут."
        button = ("Задать новый пароль", "/account/password/reset#")
    sent = True
    if valid and user.is_active:
        sent = await deliver_mail(user.email, subject, body, (button[0], public_url(button[1] + token)))
    if sent:
        await db.delete(job)
    else:
        job.next_attempt_at = utc_now() + timedelta(minutes=1)
    await db.commit()
    return sent


async def deliver_requested_link(user_id: int, purpose: MailPurpose) -> bool:
    async with async_session_maker() as db:
        return await send_next_account_link(db, user_id, purpose) is not False


async def send_password_notifications():
    async with async_session_maker() as db:
        while True:
            notification = await db.scalar(
                select(PasswordChangeNotification)
                .where(PasswordChangeNotification.next_attempt_at <= utc_now())
                .order_by(PasswordChangeNotification.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if not notification:
                return
            sent = await deliver_mail(
                notification.email,
                "Пароль изменён",
                "Пароль вашей учётной записи Школы кураторов изменён. "
                "Если это сделали не вы, восстановите доступ и обратитесь к администрации.",
            )
            if sent:
                await db.delete(notification)
            else:
                notification.next_attempt_at = utc_now() + timedelta(minutes=5)
            await db.commit()


async def notification_worker():
    while True:
        try:
            await send_password_notifications()
            async with async_session_maker() as db:
                while await send_next_account_link(db) is not None:
                    pass
        except Exception:
            logger.exception("Не удалось обработать очередь писем")
        await asyncio.sleep(30)
