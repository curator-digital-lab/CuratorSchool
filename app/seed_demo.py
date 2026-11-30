"""Учебные данные для пустой локальной базы после миграции."""

import asyncio
import secrets
from datetime import timedelta

from sqlalchemy import exists, or_, select, text
from sqlalchemy.engine import make_url

from app.auth import hash_password, utc_now
from app.config import app_settings
from app.db import async_session_maker, engine
from app.models import (
    Block, Group, GroupLessonSchedule, Lesson, LessonAttendance, LessonTest, Mentor, MentorGroup,
    Student, StudentBlockScore, StudentGroup, User, UserRoleEnum,
)
from app.services.academy import TRAINING_BLOCKS

STUDENT_EMAIL = "student@example.org"
MENTOR_EMAIL = "mentor@example.org"


async def seed_demo():
    if make_url(app_settings.DATABASE_URL).host not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("Для демо укажите отдельную пустую локальную PostgreSQL в DATABASE_URL.")

    password = secrets.token_urlsafe(16)
    password_hash = hash_password(password)
    now = utc_now()
    async with async_session_maker.begin() as db:
        await db.execute(text("SELECT pg_advisory_xact_lock(692940179)"))
        if await db.scalar(select(or_(exists(select(User.id)), exists(select(Block.id)), exists(select(Lesson.id))))):
            raise SystemExit("В базе уже есть данные. Создайте отдельную пустую базу для демо.")

        pupil = User(
            email=STUDENT_EMAIL, password_hash=password_hash, role=UserRoleEnum.student, email_verified_at=now,
            student=Student(full_name="Ученик Демо", institute="ИПГС"),
        )
        mentor = User(
            email=MENTOR_EMAIL, password_hash=password_hash, role=UserRoleEnum.mentor, email_verified_at=now,
            mentor=Mentor(full_name="Наставник Демо"),
        )
        db.add_all([pupil, mentor, *(Block(id=i, name=f"Блок {i}") for i in TRAINING_BLOCKS)])
        await db.flush()
        await db.execute(text("SELECT setval(pg_get_serial_sequence('blocks', 'id'), (SELECT max(id) FROM blocks))"))

        for block_id, title, points in ((1, "Работа в команде", 3), (2, "Практика наставничества", 0)):
            group = Group(name="Учебная команда", block_id=block_id)
            lesson = Lesson(title=title, block_id=block_id)
            db.add_all([group, lesson])
            await db.flush()
            db.add_all([
                MentorGroup(mentor_id=mentor.id, group_id=group.id),
                StudentGroup(student_id=pupil.id, group_id=group.id, block_id=block_id),
                GroupLessonSchedule(
                    group_id=group.id, lesson_id=lesson.id, ends_at=now - timedelta(hours=5 - block_id),
                    homework_due_at=now + timedelta(days=1),
                ),
                LessonAttendance(student_id=pupil.id, lesson_id=lesson.id, points=points, marked_by=mentor.id),
                StudentBlockScore(student_id=pupil.id, block_id=block_id, day1=points, total=points),
            ])
            if block_id == 1:
                db.add(LessonTest(
                    lesson_id=lesson.id, question="Что помогает команде понять задачу?",
                    options=["Обсудить цель", "Пропустить обсуждение"], correct_answer="Обсудить цель",
                ))
    await engine.dispose()
    print(f"Ученик: {STUDENT_EMAIL}\nНаставник: {MENTOR_EMAIL}\nПароль для обоих демо-аккаунтов: {password}")


if __name__ == "__main__":
    asyncio.run(seed_demo())
