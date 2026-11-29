import asyncio
import os
import re
import unittest
from datetime import timedelta
from io import BytesIO
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from openpyxl import load_workbook
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

TEST_DB = os.getenv("SCHOOL_TEST_DATABASE_URL")
with patch.dict(os.environ, {
    "DATABASE_URL": TEST_DB or "postgresql+asyncpg://localhost/unused",
    "SECRET_KEY": "school-tests-only", "ADMIN_TOKEN": "test-organizer",
    "PUBLIC_BASE_URL": "https://school.test",
}):
    from app import auth, migrate, models as m
    from app.db import get_session
    from app.main import app
    from app.services import mail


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

    async def test_export_includes_students_without_marks(self):
        async with self.sessions.begin() as db:
            assigned, new, absent, dropped = [
                m.User(email=f"{index}@example.org", role=m.UserRoleEnum.student, password_hash=self.password,
                       student=m.Student(full_name=name, institute=institute))
                for index, (name, institute) in enumerate(
                    (("В команде", "ИПГС"), ("Новый студент", None), ("Отсутствовал", "ИПГС"), ("Выбыл", "ИПГС"))
                )
            ]
            db.add_all([assigned, new, absent, dropped, m.Block(id=1, name="Первый")])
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
            student = m.User(email="legacy@example.org", role=m.UserRoleEnum.student, password_hash=self.password,
                             student=m.Student(full_name="Ученик"))
            db.add_all([student, m.Block(id=1, name="Первый")])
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
            self.assertEqual((await db.execute(select(m.StudentBlockScore.day1, m.StudentBlockScore.total))).one(), (4, 16))
            user = await db.scalar(select(m.User))
            self.assertEqual(user.telegram_reset_digest, auth.token_digest("t" * 43))
            self.assertIsNone(user.password_reset_digest)

    async def test_attendance_tests_transfers_and_restorations(self):
        pupil = m.User(email="pupil@example.org", password_hash=self.password, email_verified_at=self.now,
                       role=m.UserRoleEnum.student, student=m.Student(full_name="Ученик"))
        peer = m.User(email="other@example.org", password_hash=self.password, email_verified_at=self.now,
                      role=m.UserRoleEnum.student, student=m.Student(full_name="Другой ученик"))
        mentor = m.User(email="mentor@example.org", password_hash=self.password, email_verified_at=self.now,
                        role=m.UserRoleEnum.mentor, mentor=m.Mentor(full_name="Наставник"))
        first, second, new_team = (m.Group(name=n, block_id=b) for n, b in (("А", 1), ("Б", 2), ("В", 2)))
        a, future, unscheduled, b, quiz, d, late, f = [
            m.Lesson(title=name, block_id=block) for name, block in
            (("А", 1), ("Позже", 1), ("Без даты", 1), ("Б", 2), ("Тест", 2), ("Д", 2), ("Опоздание", 2), ("Ф", 2))
        ]
        async with self.sessions.begin() as db:
            db.add_all([m.Block(id=i, name=str(i)) for i in (1, 2)])
            await db.flush()
            db.add_all([pupil, peer, mentor, first, second, new_team, a, future, unscheduled, b, quiz, d, late, f])
            await db.flush()
            for group in (first, second):
                db.add(m.StudentGroup(student_id=pupil.id, group_id=group.id, block_id=group.block_id))
                db.add(m.MentorGroup(mentor_id=mentor.id, group_id=group.id))
            for lesson, group, days in ((a, first, -8), (b, second, -6), (quiz, second, -5), (future, first, 1)):
                db.add(m.GroupLessonSchedule(lesson_id=lesson.id, group_id=group.id,
                       ends_at=self.now + timedelta(days=days), homework_due_at=self.now + timedelta(days=2)))
            db.add(m.StudentBlockScore(student_id=pupil.id, block_id=2, day1=4, total=4))
            question = m.LessonTest(lesson_id=quiz.id, question="Выберите ответ", options=["А", "Б"], correct_answer="А")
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
        self.assertEqual((await mark(first, future, 2)).status_code, 409)
        self.assertEqual((await mark(new_team, b, 2)).status_code, 403)
        self.assertEqual((await mark(second, b, -1)).status_code, 422)
        self.assertEqual((await mark(first, a, 0)).status_code, 204)
        self.assertEqual((await mark(second, quiz, 2147483647)).status_code, 204)
        test_path = f"/api/lessons/{quiz.id}/test"
        public = (await student.get(test_path)).raise_for_status().json()
        self.assertEqual(set(public["questions"][0]), {"id", "text", "options"})
        for answer, status in (("Нет такого варианта", 422), ("Б", 204)):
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
