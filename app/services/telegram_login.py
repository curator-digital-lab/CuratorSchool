import base64
import hashlib
import json
import re
from urllib.parse import urlencode
from urllib.request import Request, build_opener

import jwt

from app.config import app_settings as settings
from app.services.telegram import NoRedirects

ISSUER = "https://oauth.telegram.org"
CALLBACK_PATH = "/account/telegram/login/callback"
jwks_client = jwt.PyJWKClient(f"{ISSUER}/.well-known/jwks.json", timeout=8)


class TelegramLoginError(RuntimeError):
    pass


def authorization_url(callback: str, state: str, verifier: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({
        "client_id": settings.TELEGRAM_LOGIN_CLIENT_ID,
        "redirect_uri": callback,
        "response_type": "code",
        "scope": "openid profile",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return f"{ISSUER}/auth?{query}"


def fetch_id_token(code: str, callback: str, verifier: str) -> str:
    payload = urlencode({
        "grant_type": "authorization_code",
        "client_id": settings.TELEGRAM_LOGIN_CLIENT_ID,
        "code": code,
        "redirect_uri": callback,
        "code_verifier": verifier,
    }).encode()
    credentials = f"{settings.TELEGRAM_LOGIN_CLIENT_ID}:{settings.TELEGRAM_LOGIN_CLIENT_SECRET}"
    basic = base64.b64encode(credentials.encode()).decode()
    request = Request(f"{ISSUER}/token", data=payload, headers={
        "Authorization": f"Basic {basic}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    })
    try:
        with build_opener(NoRedirects()).open(request, timeout=8) as response:
            data = json.load(response)
    except (OSError, ValueError):
        raise TelegramLoginError("Telegram не подтвердил вход. Начните вход заново.") from None
    token = data.get("id_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise TelegramLoginError("Ответ Telegram о входе некорректен.")
    return token


def verified_telegram_id(token: str) -> int:
    try:
        key = jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], issuer=ISSUER, audience=settings.TELEGRAM_LOGIN_CLIENT_ID,
            options={"require": ["iss", "aud", "sub", "iat", "exp", "id"], "strict_aud": True},
        )
    except (jwt.PyJWTError, ValueError):
        raise TelegramLoginError("Подтверждение входа Telegram недействительно.") from None
    telegram_id = claims["id"]
    if isinstance(telegram_id, str) and re.fullmatch(r"[0-9]{1,16}", telegram_id):
        telegram_id = int(telegram_id)
    if type(telegram_id) is not int or not 0 < telegram_id < 2**52:
        raise TelegramLoginError("Telegram не передал корректный идентификатор аккаунта.")
    return telegram_id


def exchange_identity(code: str, callback: str, verifier: str) -> int:
    return verified_telegram_id(fetch_id_token(code, callback, verifier))
