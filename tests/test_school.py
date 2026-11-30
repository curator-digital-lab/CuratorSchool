import asyncio
import base64
import hashlib
import json
import os
import re
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from openpyxl import load_workbook
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TEST_DB = os.getenv("SCHOOL_TEST_DATABASE_URL")
with patch.dict(os.environ, {
    "DATABASE_URL": TEST_DB or "postgresql+asyncpg://localhost/unused",
    "SECRET_KEY": "school-tests-only", "ADMIN_TOKEN": "test-organizer",
    "PUBLIC_BASE_URL": "https://school.test",
    "SESSION_HTTPS_ONLY": "true",
}):
    from app import auth, migrate, models as m, telegram_webhook
    from app.db import get_session
    from app.main import app
    from app.routes import telegram
    from app.services import mail, telegram as telegram_service, telegram_login


class TelegramWebhookTests(unittest.TestCase):
    def test_apply_checks_site_and_keeps_another_webhook(self):
        settings = telegram_webhook.settings
        url = "https://curatorschool.ru/account/telegram/webhook"
        secret = "s" * 43
        with (
            patch.multiple(settings, PUBLIC_BASE_URL="https://curatorschool.ru", TELEGRAM_TRANSPORT="webhook",
                           TELEGRAM_BOT_USERNAME="test_school_bot", TELEGRAM_BOT_TOKEN="123:test_token",
                           TELEGRAM_WEBHOOK_SECRET=secret),
            patch.object(telegram_webhook, "check_endpoint") as probe,
            patch.object(telegram_webhook, "bot_api") as api,
            redirect_stdout(StringIO()),
        ):
            bot = {"username": settings.TELEGRAM_BOT_USERNAME}
            api.side_effect = [bot, {"url": "https://other.test/webhook"}]
            with self.assertRaisesRegex(RuntimeError, "другому webhook"):
                telegram_webhook.configure_webhook(True)
            probe.assert_not_called()
            self.assertEqual(api.call_args_list, [call("getMe"), call("getWebhookInfo")])

            api.reset_mock()
            api.side_effect = [bot, {"url": ""}, True, {"url": url, "pending_update_count": 0}]
            telegram_webhook.configure_webhook(True)
            probe.assert_called_once_with(url)
            self.assertEqual(api.call_args_list, [
                call("getMe"), call("getWebhookInfo"),
                call("setWebhook", url=url, secret_token=secret, allowed_updates=["message"]),
                call("getWebhookInfo"),
            ])


@unittest.skipUnless(TEST_DB, "Задайте SCHOOL_TEST_DATABASE_URL для тестовой PostgreSQL")
class SchoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Каждая проверка получает свою схему с настоящими транзакциями и блокировками.
        self.schema = "school_test_" + uuid4().hex
        self.engine = create_async_engine(TEST_DB, connect_args={"server_settings": {"search_path": self.schema}})
        async with self.engine.begin() as con:
            await con.execute(text(f"CREATE SCHEMA {self.schema}"))
        self.addAsyncCleanup(self.drop_schema)
        with patch.object(migrate, "engine", self.engine):
            await migrate.migrate()
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

        async def session():
            async with self.sessions() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_session: session}))
        self.enterContext(patch.object(auth, "async_session_maker", self.sessions))
        self.enterContext(patch.object(mail, "async_session_maker", self.sessions))
        auth.attempts_by_client.clear()
        self.delivery = self.enterContext(patch.object(mail, "deliver_mail", new_callable=AsyncMock))
        self.delivery.return_value = True
        self.now = auth.utc_now()
        self.password = auth.hash_password("testpw")

    async def drop_schema(self):
        async with self.engine.begin() as con:
            await con.execute(text(f"DROP SCHEMA {self.schema} CASCADE"))
        await self.engine.dispose()

    async def browser(self):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://school.test")
        self.addAsyncCleanup(client.aclose)
        return client

    async def stamp(self, client, path="/login"):
        page = await client.get(path)
        page.raise_for_status()
        return re.search(r'name="csrf" value="([^"]+)"', page.text)[1]

    async def login(self, client, email, password="testpw"):
        response = await client.post("/login", data={"csrf": await self.stamp(client), "email": email, "password": password})
        self.assertEqual(response.status_code, 303)
        return response.headers["location"]

    async def test_health_checks_postgresql(self):
        client = await self.browser()
        response = await client.get("/healthz")
        self.assertEqual((response.status_code, response.json()), (200, {"status": "ok"}))
        async with self.sessions() as db:
            self.assertEqual((await db.scalars(select(m.Block.id).order_by(m.Block.id))).all(), [1, 2])

        async def unavailable_db():
            conn = AsyncMock()
            conn.execute.side_effect = OSError("test database is unavailable")
            yield conn

        with patch.dict(app.dependency_overrides, {get_session: unavailable_db}):
            response = await client.get("/healthz")
        self.assertEqual((response.status_code, response.json()), (503, {"status": "unavailable"}))

    async def test_official_telegram_login(self):
        client_id = "123456789"
        telegram_id = 4_200_000_003
        email = "oidc@example.org"
        async with self.sessions.begin() as db:
            db.add(m.User(
                email=email, role=m.UserRoleEnum.student, password_hash=self.password,
                email_verified_at=self.now, telegram_id=telegram_id, student=m.Student(full_name="Ученик"),
            ))
        self.enterContext(patch.multiple(
            telegram.settings, TELEGRAM_LOGIN_CLIENT_ID=client_id, TELEGRAM_LOGIN_CLIENT_SECRET="fake-client-secret",
            TELEGRAM_BOT_TOKEN="",
        ))
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        fetch_key = self.enterContext(patch.object(
            telegram_login.jwks_client, "get_signing_key_from_jwt", return_value=SimpleNamespace(key=key.public_key()),
        ))
        opener = self.enterContext(patch.object(telegram_login, "build_opener")).return_value
        browser, other_browser = await self.browser(), await self.browser()
        start_path = "/account/telegram/login"
        callback_path = telegram_login.CALLBACK_PATH
        callback = f"https://school.test{callback_path}"

        async def begin(client):
            page = (await client.get("/login")).raise_for_status()
            self.assertIn(f'action="{start_path}"', page.text)
            stamp = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            started = await client.post(start_path, data={"csrf": stamp})
            self.assertEqual(started.status_code, 303)
            url = urlsplit(started.headers["location"])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "oauth.telegram.org", "/auth"))
            params = {name: values[0] for name, values in parse_qs(url.query).items()}
            self.assertEqual(params["redirect_uri"], callback)
            self.assertEqual(params["client_id"], client_id)
            self.assertEqual(params["scope"], "openid profile")
            self.assertEqual(params["code_challenge_method"], "S256")
            self.assertNotIn("code_verifier", params)
            return params

        def signed_reply(*, signing_key=key, **overrides):
            now = int(auth.utc_now().timestamp())
            claims = {"iss": telegram_login.ISSUER, "aud": client_id, "sub": "opaque-subject",
                      "id": telegram_id, "iat": now, "exp": now + 60, **overrides}
            id_token = jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "test-key"})
            opener.open.return_value = BytesIO(json.dumps({"id_token": id_token}).encode())

        self.assertEqual((await browser.post(start_path)).status_code, 403)
        flow = await begin(browser)
        params = {"state": flow["state"], "code": "telegram-test-code"}
        self.assertEqual((await other_browser.get(callback_path, params=params)).status_code, 400)
        self.assertEqual((await browser.get(callback_path, params={**params, "state": "not-ours"})).status_code, 400)
        opener.open.assert_not_called()
        signed_reply()
        complete = await browser.get(callback_path, params=params)
        self.assertEqual(complete.status_code, 303)
        self.assertEqual(complete.headers["location"], "/account")
        self.assertIn(email, (await browser.get("/account")).text)
        self.assertEqual((await browser.get(callback_path, params=params)).status_code, 400)
        opener.open.assert_called_once()
        fetch_key.assert_called_once()
        token_request = opener.open.call_args.args[0]
        self.assertEqual(token_request.full_url, telegram_login.ISSUER + "/token")
        basic = base64.b64encode(f"{client_id}:fake-client-secret".encode()).decode()
        self.assertEqual(token_request.get_header("Authorization"), f"Basic {basic}")
        payload = parse_qs(token_request.data.decode())
        self.assertEqual(payload["redirect_uri"], [callback])
        self.assertEqual(payload["code"], [params["code"]])
        digest = hashlib.sha256(payload["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), flow["code_challenge"])

        forged = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        for overrides, expected in (
            ({"id": telegram_id + 1}, 403),
            ({"aud": "999"}, 400),
            ({"iss": "https://other.test"}, 400),
            ({"exp": 1}, 400),
            ({"signing_key": forged}, 400),
        ):
            with self.subTest(overrides=list(overrides)):
                next_flow = await begin(other_browser)
                signed_reply(**overrides)
                reply = await other_browser.get(callback_path, params={"state": next_flow["state"], "code": "code"})
                self.assertEqual(reply.status_code, expected)
                self.assertEqual((await other_browser.get("/api/streak/me")).status_code, 401)
        timeout = await begin(other_browser)
        with patch.object(telegram, "utc_now", return_value=self.now + timedelta(minutes=7)):
            reply = await other_browser.get(callback_path, params={"state": timeout["state"], "code": "code"})
        self.assertEqual(reply.status_code, 400)
        async with self.sessions() as db:
            self.assertEqual((await db.scalars(select(m.User.email))).all(), [email])

    async def test_telegram_link_recovery_and_unlink(self):
        telegram_id = 4_200_000_001
        first_email, second_email = "linked@example.org", "other@example.org"
        async with self.sessions.begin() as db:
            for name, email in (("Владелец", first_email), ("Другой ученик", second_email)):
                db.add(m.User(
                    email=email, role=m.UserRoleEnum.student, password_hash=self.password, email_verified_at=self.now,
                    student=m.Student(full_name=name, tg_link="@same_profile"),
                ))
        self.enterContext(patch.multiple(
            telegram.settings, TELEGRAM_BOT_USERNAME="test_school_bot", TELEGRAM_BOT_TOKEN="123:test_token",
            TELEGRAM_WEBHOOK_SECRET="s" * 43, TELEGRAM_TRANSPORT="webhook",
        ))
        bot = self.enterContext(patch.object(telegram_service, "bot_api"))
        first, second, visitor = await self.browser(), await self.browser(), await self.browser()
        base = "/account/telegram"
        webhook = base + "/webhook"
        webhook_headers = {"X-Telegram-Bot-Api-Secret-Token": telegram.settings.TELEGRAM_WEBHOOK_SECRET}

        async def start(client, purpose):
            page = "/account" if purpose == "link" else "/login"
            stamp = await self.stamp(client, page)
            result = await client.post(base + "/start", data={"csrf": stamp, "purpose": purpose})
            start_token = re.search(r"\?start=([A-Za-z0-9_-]{43})", result.raise_for_status().text)[1]
            if purpose == "link":
                self.assertNotIn('name="code"', result.text)
                self.assertIn(f'name="challenge" value="{auth.token_digest(start_token)}"', result.text)
            return stamp, start_token

        async def message_from_bot(start_token, *, check_sender=False):
            update = {"message": {"text": "/start " + start_token,
                                  "from": {"id": telegram_id, "is_bot": False, "first_name": "Владелец",
                                           "username": "telegram_owner"},
                                  "chat": {"id": telegram_id, "type": "private"}}}
            bot.reset_mock()
            if check_sender:
                self.assertEqual((await visitor.post(webhook, json=update)).status_code, 403)
                update["message"]["chat"]["type"] = "group"
                self.assertEqual((await visitor.post(webhook, json=update, headers=webhook_headers)).status_code, 200)
                bot.assert_not_called()
                update["message"]["chat"]["type"] = "private"
            self.assertEqual((await visitor.post(webhook, json=update, headers=webhook_headers)).status_code, 200)
            bot.assert_called_once()
            self.assertEqual(bot.call_args.args, ("sendMessage",))
            self.assertEqual(bot.call_args.kwargs["chat_id"], telegram_id)
            self.assertFalse(bot.call_args.kwargs.get("protect_content", False))
            return bot.call_args.kwargs

        async def code_from_bot(start_token):
            return re.search(r"Код: ([0-9]{6})\n", (await message_from_bot(start_token))["text"])[1]

        async def start_in_bot(start_token, *, check_sender=False):
            message = await message_from_bot(start_token, check_sender=check_sender)
            self.assertNotIn("Код:", message["text"])
            self.assertIn("Подтвердить привязку", message["text"])
            self.assertNotIn("reply_markup", message)

        async def link_status(client, start_token):
            return await client.get(base + "/link/status", params={"challenge": auth.token_digest(start_token)})

        async def confirm_link(client, stamp, start_token):
            return await client.post(base + "/link", data={"csrf": stamp, "challenge": auth.token_digest(start_token)})

        async def complete(client, stamp, code):
            return await client.post(base + "/complete", data={"csrf": stamp, "code": code})

        stamp = await self.stamp(visitor)
        self.assertEqual((await visitor.post(base + "/start", data={"csrf": stamp, "purpose": "link"})).status_code, 403)
        outdated = await visitor.post(base + "/start", data={"csrf": stamp, "purpose": "login"})
        self.assertEqual(outdated.status_code, 422)
        stamp, token = await start(visitor, "reset")
        self.assertEqual((await complete(visitor, stamp, await code_from_bot(token))).status_code, 403)

        await self.login(first, first_email)
        await self.login(second, second_email)
        stamp, token = await start(first, "link")
        self.assertEqual((await link_status(first, token)).json(), {"account": None, "bot_ready": True})
        self.assertEqual((await confirm_link(first, stamp, token)).status_code, 409)
        await start_in_bot(token, check_sender=True)
        other_stamp, _ = await start(second, "link")
        self.assertEqual((await link_status(second, token)).status_code, 410)
        self.assertEqual((await confirm_link(second, other_stamp, token)).status_code, 410)
        self.assertEqual((await link_status(first, token)).json()["account"], f"Владелец · @telegram_owner · ID {telegram_id}")
        self.assertNotIn("Telegram привязан.", (await first.get("/account")).text)
        self.assertEqual((await complete(first, stamp, "000000")).status_code, 400)
        race = await asyncio.gather(confirm_link(first, stamp, token), confirm_link(first, stamp, token))
        self.assertEqual(sorted(result.status_code for result in race), [204, 410])
        stamp, token = await start(second, "link")
        await start_in_bot(token)
        self.assertEqual((await confirm_link(second, stamp, token)).status_code, 409)

        stamp, token = await start(visitor, "reset")
        correct = await code_from_bot(token)
        wrong = "000000" if correct != "000000" else "000001"
        self.assertEqual((await complete(visitor, stamp, "abc123")).status_code, 422)
        for expected in [400, 400, 400, 400, 429]:
            self.assertEqual((await complete(visitor, stamp, wrong)).status_code, expected)
        self.assertEqual((await complete(visitor, stamp, correct)).status_code, 400)

        stamp, token = await start(visitor, "reset")
        reset_page = await complete(visitor, stamp, await code_from_bot(token))
        reset_token = re.search(r'id="link-token" value="([A-Za-z0-9_-]{43})"', reset_page.raise_for_status().text)[1]
        reset_data = {"csrf": stamp, "token": reset_token, "password": "newpass"}
        reset_path = "/account/password/reset"
        self.assertEqual((await visitor.post(reset_path, data=reset_data)).status_code, 200)
        reset_data["csrf"] = await self.stamp(visitor)
        self.assertEqual((await visitor.post(reset_path, data=reset_data)).status_code, 400)

        await self.login(first, first_email, "newpass")
        stamp, token = await start(visitor, "reset")
        stale_code = await code_from_bot(token)
        unlink_stamp = await self.stamp(first, "/account")
        await first.post(base + "/unlink", data={"csrf": unlink_stamp, "password": "testpw"})
        self.assertIn("Неверный текущий пароль", (await first.get("/account")).text)
        await first.post(base + "/unlink", data={"csrf": unlink_stamp, "password": "newpass"})
        self.assertNotIn("Telegram привязан.", (await first.get("/account")).text)
        second_stamp, second_token = await start(second, "link")
        await start_in_bot(second_token)
        self.assertEqual((await confirm_link(second, second_stamp, second_token)).status_code, 204)
        self.assertEqual((await complete(visitor, stamp, stale_code)).status_code, 403)
        self.assertEqual((await visitor.get("/api/streak/me")).status_code, 401)
        async with self.sessions() as db:
            links = dict((await db.execute(select(m.User.email, m.User.telegram_id))).all())
        self.assertEqual(links, {first_email: None, second_email: telegram_id})

    async def test_local_telegram_polling_receives_bot_updates(self):
        email = "local-telegram@example.org"
        telegram_id = 4_200_000_002
        async with self.sessions.begin() as db:
            db.add(m.User(email=email, role=m.UserRoleEnum.student, password_hash=self.password,
                          email_verified_at=self.now, student=m.Student(full_name="Ученик")))
        self.enterContext(patch.multiple(
            telegram.settings, TELEGRAM_TRANSPORT="polling", PUBLIC_BASE_URL="http://127.0.0.1:8000",
            TELEGRAM_BOT_USERNAME="test_school_bot", TELEGRAM_BOT_TOKEN="123:test_token", TELEGRAM_WEBHOOK_SECRET="",
        ))
        self.enterContext(patch.object(telegram_service, "async_session_maker", self.sessions))
        visitor = await self.browser()
        await self.login(visitor, email)
        stamp = await self.stamp(visitor, "/account")
        started = await visitor.post("/account/telegram/start", data={"csrf": stamp, "purpose": "link"})
        token = re.search(r"\?start=([A-Za-z0-9_-]{43})", started.raise_for_status().text)[1]
        self.assertNotIn('name="code"', started.text)
        challenge = auth.token_digest(token)
        offline = await visitor.get("/account/telegram/link/status", params={"challenge": challenge})
        self.assertEqual(offline.json(), {"account": None, "bot_ready": False})
        update = {"update_id": 71, "message": {
            "text": "/start " + token, "from": {"id": telegram_id, "is_bot": False},
            "chat": {"id": telegram_id, "type": "private"},
        }}
        self.assertEqual((await visitor.post("/account/telegram/webhook", json=update)).status_code, 403)
        with patch.object(telegram_service, "bot_api") as api:
            api.side_effect = [{"username": "test_school_bot"}, {"url": "https://other.test/webhook"}]
            await asyncio.wait_for(telegram_service.telegram_polling_worker(), timeout=5)
            self.assertEqual(api.call_args_list, [call("getMe"), call("getWebhookInfo")])

            api.reset_mock()
            api.side_effect = [
                {"username": "test_school_bot"}, {"url": ""}, [update], {},
                telegram_service.TelegramAPIError("Polling stopped", 409),
            ]
            await asyncio.wait_for(telegram_service.telegram_polling_worker(), timeout=5)
            self.assertEqual(api.call_args_list[2].kwargs["offset"], 0)
            self.assertEqual(api.call_args_list[2].kwargs["timeout"], 0)
            self.assertEqual(api.call_args_list[3].args, ("sendMessage",))
            self.assertEqual(api.call_args_list[4].kwargs["offset"], 72)
            self.assertNotIn("Код:", api.call_args_list[3].kwargs["text"])
        status = await visitor.get("/account/telegram/link/status", params={"challenge": challenge})
        self.assertEqual(status.json()["account"], f"ID {telegram_id}")
        completed = await visitor.post("/account/telegram/link", data={"csrf": stamp, "challenge": challenge})
        self.assertEqual(completed.status_code, 204)
        self.assertIn("Telegram привязан.", (await visitor.get("/account")).text)

    async def test_export_includes_students_without_marks(self):
        async with self.sessions.begin() as db:
            assigned, new, absent, dropped = [
                m.User(email=f"{index}@example.org", role=m.UserRoleEnum.student, password_hash=self.password,
                       student=m.Student(full_name=name, institute=institute))
                for index, (name, institute) in enumerate(
                    (("В команде", "ИПГС"), ("Новый студент", None), ("Отсутствовал", "ИПГС"), ("Выбыл", "ИПГС"))
                )
            ]
            db.add_all([assigned, new, absent, dropped])
            await db.flush()
            group = m.Group(name="Команда", block_id=1)
            db.add(group)
            await db.flush()
            db.add_all([
                m.StudentGroup(student_id=assigned.id, group_id=group.id, block_id=1),
                m.StudentBlockScore(student_id=absent.id, block_id=1, day1=0),
                m.StudentBlockScore(student_id=dropped.id, block_id=1, day1=3, dropout=True),
            ])
        client = await self.browser()
        await client.post("/login", data={"csrf": await self.stamp(client), "token": "test-organizer"})
        for institute, expected_unassigned in (("", ["Новый студент"]), ("ИПГС", [])):
            result = await client.get("/export/download", params={"institute": institute})
            book = load_workbook(BytesIO(result.raise_for_status().content))
            first = {row[0]: row[6] for row in book["1 блок"].iter_rows(min_row=2, values_only=True)}
            self.assertEqual(first, {"В команде": None, "Отсутствовал": 0})
            self.assertEqual(
                [row[0] for row in book["Без распределения"].iter_rows(min_row=2, values_only=True)],
                expected_unassigned,
            )
            self.assertEqual(book["2 блок"].max_row, 1)
            book.close()

    async def test_confirmation_and_recovery(self):
        first, second = await self.browser(), await self.browser()
        old, new = "first@example.org", "corrected@example.org"
        self.delivery.return_value = False
        result = await first.post("/register", data={
            "csrf": await self.stamp(first, "/register"), "email": old, "password": "testpw", "full_name": "Ученик",
        })
        self.assertIn("mail=failed", result.headers["location"])
        old_token = self.delivery.await_args.args[3][1].split("#")[1]
        stamp = await self.stamp(first, "/account/pending")
        self.assertEqual((await first.get("/api/streak/me")).status_code, 403)
        await first.post("/account/password/forgot", data={"csrf": stamp, "email": old})
        self.assertEqual(self.delivery.await_count, 1)

        self.delivery.return_value = True
        await first.post("/account/verification/email", data={"csrf": stamp, "email": new})
        address, _, _, button = self.delivery.await_args.args
        self.assertEqual((address, button[0]), (new, "Подтвердить почту"))
        corrected_token = button[1].split("#")[1]
        other_stamp = await self.stamp(second, "/account/verify")

        async def verify(token):
            return await second.post("/account/verify", data={"csrf": other_stamp, "token": token})

        self.assertEqual((await verify(old_token)).status_code, 400)
        async with self.sessions.begin() as db:
            await db.execute(update(m.User).values(email_verification_sent_at=self.now - timedelta(minutes=2)))
        await first.post("/account/verification/resend", data={"csrf": stamp})
        token = self.delivery.await_args.args[3][1].split("#")[1]
        self.assertNotEqual(token, corrected_token)
        self.assertEqual((await verify(corrected_token)).status_code, 400)
        self.assertIn("Почта подтверждена", (await verify(token)).text)
        self.assertEqual((await verify(token)).status_code, 400)
        self.assertEqual(await self.login(second, new), "/account")
        self.assertEqual(self.delivery.await_count, 3)

        async with self.sessions.begin() as db:
            await db.execute(update(m.User).values(telegram_reset_digest=auth.token_digest("t" * 43),
                                                   telegram_reset_deadline=self.now + timedelta(minutes=20)))
        self.delivery.return_value = False
        await first.post("/account/password/forgot", data={"csrf": stamp, "email": new})
        reset = self.delivery.await_args.args[3][1].split("#")[1]
        self.delivery.return_value = True
        async with self.sessions() as db:
            await db.execute(update(m.AccountLinkMail).values(next_attempt_at=self.now))
            await db.commit()
            self.assertTrue(await mail.send_next_account_link(db))
            self.assertIsNone(await mail.send_next_account_link(db))
        self.assertEqual(self.delivery.await_args.args[3][1].split("#")[1], reset)
        check = "/account/password/reset/check"
        self.assertEqual((await first.post(check, data={"csrf": stamp, "token": "t" * 43})).status_code, 204)
        payload = {"csrf": stamp, "token": reset, "password": "newpass"}
        self.assertEqual((await first.post("/account/password/reset", data=payload)).status_code, 200)
        self.assertEqual((await second.get("/api/streak/me")).status_code, 401)
        payload["csrf"] = await self.stamp(first)
        self.assertEqual((await first.post(check, data={"csrf": payload["csrf"], "token": "t" * 43})).status_code, 400)
        self.assertEqual((await first.post("/account/password/reset", data=payload)).status_code, 400)
        self.assertEqual(await self.login(first, new, "newpass"), "/account")
        await mail.send_password_notifications()
        self.assertEqual(self.delivery.await_args.args[:2], (new, "Пароль изменён"))

    async def test_existing_unverified_user(self):
        async with self.sessions.begin() as db:
            db.add(m.User(email="old@example.org", role=m.UserRoleEnum.student, password_hash=self.password,
                          student=m.Student(full_name="Ученик")))
        client = await self.browser()
        for _ in range(2):
            self.assertEqual(await self.login(client, "old@example.org"), "/account/pending")
        self.assertEqual(self.delivery.await_count, 1)

    async def test_upgrade_preserves_marks_and_active_links_on_rerun(self):
        async with self.sessions.begin() as db:
            await db.execute(update(m.Block).where(m.Block.id == 1).values(name="Первый учебный блок"))
            student = m.User(email="legacy@example.org", role=m.UserRoleEnum.student, password_hash=self.password,
                             student=m.Student(full_name="Ученик"))
            db.add(student)
            await db.flush()
            lessons = [m.Lesson(title=str(i), block_id=1) for i in range(4)]
            db.add_all(lessons)
            await db.flush()
            db.add(m.LessonAttendance(student_id=student.id, lesson_id=lessons[-1].id, points=9))
            db.add(m.StudentBlockScore(student_id=student.id, block_id=1, day1=4, total=7))
            await db.execute(text("ALTER TABLE student_block_scores ALTER COLUMN total TYPE integer"))
            await db.execute(text("ALTER TABLE users ADD COLUMN password_reset_via_telegram boolean DEFAULT false"))
            await db.execute(text("""UPDATE users SET password_reset_via_telegram=true, password_reset_digest=:digest,
                                      password_reset_deadline=now()+interval '10 minutes'"""),
                             {"digest": auth.token_digest("t" * 43)})
        with patch.object(migrate, "engine", self.engine):
            await migrate.migrate()
            await migrate.migrate()
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(m.Block.name).where(m.Block.id == 1)), "Первый учебный блок")
            self.assertEqual((await db.execute(select(m.StudentBlockScore.day1, m.StudentBlockScore.total))).one(), (4, 16))
            user = await db.scalar(select(m.User))
            self.assertEqual(user.telegram_reset_digest, auth.token_digest("t" * 43))
            self.assertIsNone(user.password_reset_digest)

    async def test_attendance_tests_transfers_and_restorations(self):
        pupil = m.User(email="pupil@example.org", password_hash=self.password, email_verified_at=self.now,
                       role=m.UserRoleEnum.student, student=m.Student(full_name="Ученик", institute="IPGS"))
        peer = m.User(email="other@example.org", password_hash=self.password, email_verified_at=self.now,
                      role=m.UserRoleEnum.student, student=m.Student(full_name="Другой ученик", institute="Старое название"))
        mentor = m.User(email="mentor@example.org", password_hash=self.password, email_verified_at=self.now,
                        role=m.UserRoleEnum.mentor, mentor=m.Mentor(full_name="Наставник"))
        first, second, new_team = (m.Group(name=n, block_id=b) for n, b in (("А", 1), ("Б", 2), ("В", 2)))
        a, future, unscheduled, b, quiz, d, late, f = [
            m.Lesson(title=name, block_id=block) for name, block in
            (("А", 1), ("Позже", 1), ("Без даты", 1), ("Б", 2), ("Тест", 2), ("Д", 2), ("Опоздание", 2), ("Ф", 2))
        ]
        async with self.sessions.begin() as db:
            db.add_all([pupil, peer, mentor, first, second, new_team, a, future, unscheduled, b, quiz, d, late, f])
            await db.flush()
            for group in (first, second):
                db.add(m.StudentGroup(student_id=pupil.id, group_id=group.id, block_id=group.block_id))
                db.add(m.MentorGroup(mentor_id=mentor.id, group_id=group.id))
            for lesson, group, days in ((a, first, -8), (b, second, -6), (quiz, second, -5), (future, first, 1)):
                db.add(m.GroupLessonSchedule(lesson_id=lesson.id, group_id=group.id,
                       ends_at=self.now + timedelta(days=days), homework_due_at=self.now + timedelta(days=2)))
            db.add(m.StudentBlockScore(student_id=pupil.id, block_id=2, day1=4, total=4))
            question = m.LessonTest(lesson_id=quiz.id, question="Выберите ответ",
                                    options=["А", " Б "], correct_answer="А")
            late_question = m.LessonTest(lesson_id=late.id, question="Ответ", correct_answer="Да")
            db.add_all([question, late_question])

        student, teacher, organizer = await self.browser(), await self.browser(), await self.browser()
        await self.login(student, pupil.email)
        await self.login(teacher, mentor.email)
        await organizer.post("/login", data={"csrf": await self.stamp(organizer), "token": "test-organizer"})
        student_stamp = await self.stamp(student, "/account")
        sh = {"X-CSRF-Token": student_stamp}
        mh = {"X-CSRF-Token": await self.stamp(teacher, "/account")}

        async def mark(group, lesson, points):
            return await teacher.put(f"/api/mentor/groups/{group.id}/lessons/{lesson.id}/attendance/{pupil.id}",
                                     json={"points": points}, headers=mh)

        async def streak():
            return (await student.get("/api/streak/me")).raise_for_status().json()

        async def restore(lesson):
            return await student.post(f"/api/streak/restore/{lesson.id}", headers=sh)

        for path in ("/student-rating", "/account/attendance", f"/students/{pupil.id}", "/export/download",
                     f"/mentors/block/2/group/{second.id}/students", f"/mentors/block/2/group/{second.id}/tests"):
            self.assertEqual((await student.get(path)).status_code, 403, path)
        old_rating = (await organizer.get("/student-rating")).raise_for_status().json()
        self.assertEqual({row["id"]: row["institute"] for row in old_rating}, {pupil.id: "ИПГС", peer.id: None})
        filtered = (await organizer.get("/student-rating", params={"institute": "IPGS"})).raise_for_status().json()
        self.assertEqual([(row["id"], row["score"]) for row in filtered], [(pupil.id, 4)])
        self.assertEqual((await mark(first, future, 2)).status_code, 409)
        self.assertEqual((await mark(new_team, b, 2)).status_code, 403)
        self.assertEqual((await mark(second, b, -1)).status_code, 422)
        self.assertEqual((await mark(first, a, 0)).status_code, 204)
        self.assertEqual((await mark(second, quiz, 2147483647)).status_code, 204)
        filtered = (await organizer.get("/student-rating", params={"institute": "IPGS"})).raise_for_status().json()
        self.assertEqual(filtered[0]["score"], 4 + 2147483647)
        test_path = f"/api/lessons/{quiz.id}/test"
        public = (await student.get(test_path)).raise_for_status().json()
        self.assertEqual(set(public["questions"][0]), {"id", "text", "options"})
        for answer, status in (("Нет такого варианта", 422), (" Б ", 204)):
            response = await student.put(test_path, headers=sh, json={"answers": {str(question.id): answer}})
            self.assertEqual(response.status_code, status)
        self.assertEqual((await streak())["length"], 2)
        attempts = await asyncio.gather(restore(a), restore(a))
        self.assertEqual(sorted(r.status_code for r in attempts), [200, 409])
        self.assertEqual(await streak(), {"length": 3, "restorations_left": 2, "restorable_lesson_id": None})

        async with self.sessions.begin() as db:
            deadline = self.now - timedelta(days=4)
            await db.execute(update(m.GroupLessonSchedule).where(m.GroupLessonSchedule.lesson_id == quiz.id)
                             .values(homework_due_at=deadline))
            await db.execute(update(m.TestAttempt).where(m.TestAttempt.lesson_id == quiz.id)
                             .values(started_at=deadline - timedelta(minutes=2), finished_at=deadline))
        self.assertEqual((await streak())["length"], 3)
        async with self.sessions.begin() as db:
            for lesson in (d, late, f):
                db.add(m.GroupLessonSchedule(group_id=second.id, lesson_id=lesson.id,
                       ends_at=self.now - timedelta(days=3), homework_due_at=self.now - timedelta(days=1)))
        for lesson, points in ((d, 0), (late, 1), (f, 0)):
            self.assertEqual((await mark(second, lesson, points)).status_code, 204)
        self.assertEqual((await mark(second, late, 3)).status_code, 204)
        self.assertEqual((await student.put(f"/api/lessons/{late.id}/test", headers=sh,
                         json={"answers": {str(late_question.id): "Да"}})).status_code, 204)
        for lesson in (f, late):
            self.assertEqual((await restore(lesson)).status_code, 200)
        self.assertEqual((await restore(d)).status_code, 409)
        self.assertEqual(await streak(), {"length": 2, "restorations_left": 0, "restorable_lesson_id": None})

        async with self.sessions.begin() as db:
            total = await db.scalar(select(m.StudentBlockScore.total).where(m.StudentBlockScore.block_id == 2))
            self.assertEqual(total, 4 + 2147483647 + 3)
            db.add(m.GroupLessonSchedule(group_id=new_team.id, lesson_id=quiz.id,
                   ends_at=self.now + timedelta(days=4), homework_due_at=self.now + timedelta(days=5)))
        placed = await organizer.post(f"/students/{pupil.id}/placement", data={
            "csrf": await self.stamp(organizer, f"/students/{pupil.id}/placement"),
            "block1_group": first.id, "block2_group": new_team.id,
        })
        self.assertEqual(placed.status_code, 303)
        self.assertTrue((await student.get(test_path)).raise_for_status().json()["submitted"])
        self.assertEqual((await streak())["length"], 2)
        self.assertEqual((await mark(second, quiz, 1)).status_code, 403)
        ranked = (await student.get("/api/streak/ranking")).raise_for_status().json()
        self.assertEqual([(row["student_id"], row["streak_length"]) for row in ranked], [(pupil.id, 2), (peer.id, 0)])
        self.assertEqual(set(ranked[0]), {"student_id", "full_name", "rank", "streak_length"})
