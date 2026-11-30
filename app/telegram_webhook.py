import argparse
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from app.config import app_settings as settings
from app.services.mail import public_url
from app.services.telegram import NoRedirects, TelegramAPIError, bot_api

WEBHOOK_PATH = "/account/telegram/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def check_endpoint(url: str):
    request = Request(
        url, data=b"{}", headers={
            "Content-Type": "application/json",
            SECRET_HEADER: settings.TELEGRAM_WEBHOOK_SECRET,
        },
    )
    try:
        with build_opener(NoRedirects()).open(request, timeout=10) as response:
            reply = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Webhook сайта вернул HTTP {exc.code}. Проверьте приложение и настройки HTTPS.") from None
    except (URLError, OSError, ValueError):
        raise RuntimeError("Не удалось получить ответ от webhook сайта. Проверьте домен и HTTPS.") from None
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise RuntimeError("Сайт не подтвердил готовность webhook.")


def configure_webhook(apply: bool):
    if settings.TELEGRAM_TRANSPORT != "webhook":
        raise RuntimeError("Для регистрации webhook выберите TELEGRAM_TRANSPORT=webhook.")
    if not settings.telegram_available:
        raise RuntimeError("Заполните TELEGRAM_BOT_USERNAME, TELEGRAM_BOT_TOKEN и TELEGRAM_WEBHOOK_SECRET.")
    url = public_url(WEBHOOK_PATH)
    if not url.startswith("https://"):
        raise RuntimeError("Для Telegram webhook нужен PUBLIC_BASE_URL по HTTPS.")
    bot = bot_api("getMe")
    if (bot.get("username") or "").casefold() != settings.TELEGRAM_BOT_USERNAME.casefold():
        raise RuntimeError("Имя бота в TELEGRAM_BOT_USERNAME не соответствует токену.")
    info = bot_api("getWebhookInfo")
    if apply:
        if info.get("url") and info["url"] != url:
            raise RuntimeError("Бот уже подключён к другому webhook. Для этой интеграции укажите отдельного бота.")
        check_endpoint(url)
        if bot_api("setWebhook", url=url, secret_token=settings.TELEGRAM_WEBHOOK_SECRET, allowed_updates=["message"]) is not True:
            raise RuntimeError("Telegram не подтвердил регистрацию webhook.")
        info = bot_api("getWebhookInfo")

    print(f"Бот: @{bot['username']}")
    print(f"Webhook для сайта: {url}")
    print(f"Webhook зарегистрирован для этого сайта: {'да' if info.get('url') == url else 'нет'}")
    print(f"Обновлений в очереди: {info['pending_update_count']}")
    if info.get("last_error_date"):
        print("Telegram зафиксировал ошибку доставки. Проверьте HTTPS и журналы сервера.")
    if apply and info.get("url") != url:
        raise RuntimeError("Telegram не подтвердил итоговый адрес webhook.")


def main():
    parser = argparse.ArgumentParser(description="Проверка и подключение webhook для входа через Telegram")
    parser.add_argument("--apply", action="store_true", help="Зарегистрировать webhook после проверки настроек и сайта")
    args = parser.parse_args()
    try:
        configure_webhook(args.apply)
    except (TelegramAPIError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
