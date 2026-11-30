import re
from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DOTENV_PATH = '.env'


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=DOTENV_PATH, env_file_encoding="utf-8", extra="allow", hide_input_in_errors=True,
    )

    DATABASE_URL: str = Field(min_length=1, repr=False)
    SECRET_KEY: str = Field(min_length=1, repr=False)
    ADMIN_TOKEN: str = Field(default="", repr=False)
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    SESSION_HTTPS_ONLY: bool = True
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_SECURITY: Literal["starttls", "ssl", "none"] = "starttls"
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = Field(default="", repr=False)
    MAIL_FROM: str = ""
    TELEGRAM_TRANSPORT: Literal["webhook", "polling"] = "webhook"
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_BOT_TOKEN: str = Field(default="", repr=False)
    TELEGRAM_WEBHOOK_SECRET: str = Field(default="", repr=False)
    TELEGRAM_LOGIN_CLIENT_ID: str = ""
    TELEGRAM_LOGIN_CLIENT_SECRET: str = Field(default="", repr=False)

    @property
    def telegram_login_available(self) -> bool:
        return bool(
            self.PUBLIC_BASE_URL.startswith("https://")
            and self.SESSION_HTTPS_ONLY
            and re.fullmatch(r"[1-9][0-9]{0,15}", self.TELEGRAM_LOGIN_CLIENT_ID)
            and self.TELEGRAM_LOGIN_CLIENT_SECRET
        )

    @property
    def telegram_available(self) -> bool:
        if not (
            re.fullmatch(r"[A-Za-z0-9_]{5,32}", self.TELEGRAM_BOT_USERNAME)
            and re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self.TELEGRAM_BOT_TOKEN)
        ):
            return False
        if self.TELEGRAM_TRANSPORT == "polling":
            try:
                parts = urlsplit(self.PUBLIC_BASE_URL)
            except ValueError:
                return False
            return parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        return bool(re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.TELEGRAM_WEBHOOK_SECRET))


app_settings = AppSettings()

# Словарь перевода институтов на английский
INSTITUTE_MAP = {
    "ИПГС": "IPGS",
    "ИГЭС": "IGES",
    "ИЦТМС": "ICTMS",
    "ИАГ": "IAG",
    "ИЭУКСН": "IEUKSN",
    "ИИЭСМ": "IIESM",
    "МФ": "MF"
}
# реверсиим словарик. Раньше было: ru -> en, сейчас ru -> en + en -> ru
for key, value in list(INSTITUTE_MAP.items()):
    INSTITUTE_MAP[value] = key


# for pydantic schema
class InstituteEnum(StrEnum):
    IPGS = 'IPGS'
    IGES = 'IGES'
    ICTMS = 'ICTMS'
    IAG = 'IAG'
    IEUKSN = 'IEUKSN'
    IIESM = 'IIESM'
    MF = 'MF'


RATING_UPDATE_TIME = 300    # время жизни кеша рейтинга в секундах
