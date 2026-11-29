import re
from enum import StrEnum
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

DOTENV_PATH = '.env'


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=DOTENV_PATH, env_file_encoding="utf-8", extra="allow"
    )

    DATABASE_URL: str
    SECRET_KEY: str
    ADMIN_TOKEN: str
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    SESSION_HTTPS_ONLY: bool = True
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_SECURITY: Literal["starttls", "ssl", "none"] = "starttls"
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    MAIL_FROM: str = ""
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_WEBHOOK_SECRET: str = ""

    @property
    def telegram_available(self) -> bool:
        return bool(
            re.fullmatch(r"[A-Za-z0-9_]{5,32}", self.TELEGRAM_BOT_USERNAME)
            and re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self.TELEGRAM_BOT_TOKEN)
            and re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.TELEGRAM_WEBHOOK_SECRET)
        )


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
