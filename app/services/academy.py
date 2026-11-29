from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, exists, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import utc_now
from app.models import (
    Group, GroupLessonSchedule, Lesson, LessonAttendance, LessonTest, Mentor, MentorGroup, StreakRestoration,
    Student, StudentBlockScore, StudentGroup, StudentLessonHistory, TestAttempt, User, UserRoleEnum,
)

TRAINING_BLOCKS = (1, 2)
RESTORATION_LIMIT = 3
LEGACY_DAYS = ("day1", "day2", "day3")


def available_mentors():
    return (
        select(Mentor.user_id, Mentor.full_name)
        .join(User, User.id == Mentor.user_id)
        .where(User.role == UserRoleEnum.mentor, User.is_active.is_(True))
    )


class StreakStatus(BaseModel):
    length: int = 0
    restorations_left: int = RESTORATION_LIMIT
    restorable_lesson_id: int | None = None


@dataclass
class Progress:
    streak: StreakStatus
    lessons: list[dict]


def enrollments():
    ranked = (
        select(
            StudentGroup.student_id, StudentGroup.group_id, StudentGroup.block_id,
            func.row_number().over(
                partition_by=(StudentGroup.student_id, StudentGroup.block_id), order_by=StudentGroup.id.desc()
            ).label("position"),
        )
        .where(StudentGroup.block_id.in_(TRAINING_BLOCKS))
        .subquery()
    )
    return (
        select(ranked.c.student_id, ranked.c.group_id, ranked.c.block_id)
        .join(Group, and_(Group.id == ranked.c.group_id, Group.block_id == ranked.c.block_id))
        .where(ranked.c.position == 1)
        .subquery()
    )


async def remember_ended_lessons(db: AsyncSession, student_id: int, group_id: int):
    schedule = GroupLessonSchedule
    await db.execute(insert(StudentLessonHistory).from_select(
        ["student_id", "lesson_id", "ends_at", "homework_due_at"],
        select(literal(student_id), schedule.lesson_id, schedule.ends_at, schedule.homework_due_at)
        .where(schedule.group_id == group_id, schedule.ends_at <= utc_now()),
    ).on_conflict_do_nothing())


def student_calendar():
    enrolled = enrollments()
    history = StudentLessonHistory
    schedule = GroupLessonSchedule
    current = (
        select(enrolled.c.student_id, Lesson.id.label("lesson_id"), schedule.ends_at, schedule.homework_due_at)
        .join(Lesson, Lesson.block_id == enrolled.c.block_id)
        .outerjoin(schedule, and_(schedule.group_id == enrolled.c.group_id, schedule.lesson_id == Lesson.id))
        .where(~exists().where(history.student_id == enrolled.c.student_id, history.lesson_id == Lesson.id))
    )
    return current.union_all(
        select(history.student_id, history.lesson_id, history.ends_at, history.homework_due_at)
    ).subquery()


async def load_progress(db: AsyncSession, student_ids: list[int] | None = None) -> dict[int, Progress]:
    calendar = student_calendar()
    lessons = select(
        Lesson.id, Lesson.title, Lesson.block_id,
        func.row_number().over(partition_by=Lesson.block_id, order_by=Lesson.id).label("position"),
    ).where(Lesson.block_id.in_(TRAINING_BLOCKS)).subquery()

    has_test = exists().where(LessonTest.lesson_id == lessons.c.id)
    completed = exists().where(
        TestAttempt.student_id == calendar.c.student_id,
        TestAttempt.lesson_id == lessons.c.id,
        TestAttempt.finished_at <= calendar.c.homework_due_at,
    )
    stmt = (
        select(
            calendar.c.student_id, lessons.c.id.label("lesson_id"), lessons.c.title, lessons.c.block_id,
            lessons.c.position, calendar.c.ends_at, calendar.c.homework_due_at,
            LessonAttendance.points, StudentBlockScore.day1, StudentBlockScore.day2, StudentBlockScore.day3,
            has_test.label("has_test"), completed.label("completed"),
        )
        .select_from(calendar)
        .join(lessons, lessons.c.id == calendar.c.lesson_id)
        .outerjoin(LessonAttendance, and_(
            LessonAttendance.student_id == calendar.c.student_id, LessonAttendance.lesson_id == lessons.c.id,
        ))
        .outerjoin(StudentBlockScore, and_(
            StudentBlockScore.student_id == calendar.c.student_id, StudentBlockScore.block_id == lessons.c.block_id,
        ))
        .order_by(calendar.c.student_id, calendar.c.ends_at.nulls_last(), lessons.c.block_id, lessons.c.position)
    )
    restored_stmt = select(StreakRestoration.student_id, StreakRestoration.lesson_id)
    if student_ids is not None:
        stmt = stmt.where(calendar.c.student_id.in_(student_ids))
        restored_stmt = restored_stmt.where(StreakRestoration.student_id.in_(student_ids))
    progress = {}
    restored = {}
    for student_id, lesson_id in (await db.execute(restored_stmt)):
        if student_id not in progress:
            progress[student_id] = Progress(StreakStatus(), [])
            restored[student_id] = set()
        restored[student_id].add(lesson_id)
        progress[student_id].streak.restorations_left -= 1

    now = utc_now()
    pending_students = set()
    for row in (await db.execute(stmt)):
        student_id = row.student_id
        if student_id not in progress:
            progress[student_id] = Progress(StreakStatus(), [])
        entry = progress[student_id]
        points = row.points
        # Исторический журнал сопоставляет дни первым трём занятиям по ID.
        if points is None and row.position <= len(LEGACY_DAYS):
            points = getattr(row, LEGACY_DAYS[row.position - 1])
        ended = row.ends_at is not None and row.ends_at <= now

        if ended and row.lesson_id in restored.get(student_id, ()):
            state = "restored"
        elif ended and (points == 0 or (row.has_test and not row.completed and now > row.homework_due_at)):
            state = "missed"
            if entry.streak.restorations_left:
                entry.streak.restorable_lesson_id = row.lesson_id
            entry.streak.length = 0
            pending_students.discard(student_id)
        elif ended and points is not None and points > 0 and (not row.has_test or row.completed):
            state = "completed"
        else:
            state = "pending"
            # Последующие занятия подождут, пока определится результат этого шага.
            if ended:
                pending_students.add(student_id)
        if state in {"completed", "restored"} and student_id not in pending_students:
            entry.streak.length += 1
        entry.lessons.append({
            "id": row.lesson_id, "title": row.title, "block_id": row.block_id, "state": state,
            "test_available": ended and row.has_test, "test_due_at": row.homework_due_at if row.has_test else None,
        })
    return progress


async def student_progress(db: AsyncSession, student_id: int) -> Progress:
    return (await load_progress(db, [student_id])).get(student_id) or Progress(StreakStatus(), [])


async def lock_student(db: AsyncSession, student_id: int):
    if not await db.scalar(select(Student.user_id).where(Student.user_id == student_id).with_for_update()):
        raise HTTPException(404, "Ученик не найден")


async def restore_streak(db: AsyncSession, student_id: int, lesson_id: int) -> StreakStatus:
    await lock_student(db, student_id)
    progress = await student_progress(db, student_id)
    streak = progress.streak
    if streak.restorations_left == 0 or streak.restorable_lesson_id != lesson_id:
        raise HTTPException(409, "Этот шаг серии уже восстановлен или недоступен")
    db.add(StreakRestoration(
        student_id=student_id, lesson_id=lesson_id, attempt=RESTORATION_LIMIT - streak.restorations_left + 1,
    ))
    await db.flush()
    result = (await student_progress(db, student_id)).streak
    await db.commit()
    return result


async def scheduled_lesson(db: AsyncSession, student_id: int, lesson_id: int):
    enrolled = enrollments()
    row = (await db.execute(
        select(Lesson, GroupLessonSchedule)
        .join(enrolled, enrolled.c.block_id == Lesson.block_id)
        .join(GroupLessonSchedule, and_(
            GroupLessonSchedule.group_id == enrolled.c.group_id, GroupLessonSchedule.lesson_id == Lesson.id,
        ))
        .where(enrolled.c.student_id == student_id, Lesson.id == lesson_id)
    )).one_or_none()
    if not row:
        raise HTTPException(404, "Занятие отсутствует в расписании ученика")
    return row


async def mark_attendance(db: AsyncSession, mentor_id: int, group_id: int, lesson_id: int, student_id: int, points: int):
    await lock_student(db, student_id)
    lesson, schedule = await scheduled_lesson(db, student_id, lesson_id)
    if schedule.group_id != group_id or not await db.scalar(
        select(exists().where(MentorGroup.mentor_id == mentor_id, MentorGroup.group_id == group_id))
    ):
        raise HTTPException(403, "Выставлять баллы можно только ученикам своей группы")
    if utc_now() < schedule.ends_at:
        raise HTTPException(409, "Выставить баллы можно после занятия")
    attendance = await db.get(LessonAttendance, (student_id, lesson_id))
    previous_points = attendance.points if attendance else 0
    if not attendance:
        attendance = LessonAttendance(student_id=student_id, lesson_id=lesson_id)
        db.add(attendance)
    attendance.points = points
    attendance.marked_by = mentor_id

    first_lessons = (await db.scalars(
        select(Lesson.id).where(Lesson.block_id == lesson.block_id).order_by(Lesson.id).limit(len(LEGACY_DAYS))
    )).all()
    legacy = await db.scalar(select(StudentBlockScore).where(
        StudentBlockScore.student_id == student_id, StudentBlockScore.block_id == lesson.block_id,
    ).with_for_update())
    if not legacy:
        legacy = StudentBlockScore(student_id=student_id, block_id=lesson.block_id, total=0)
        db.add(legacy)
    if lesson_id in first_lessons:
        day = LEGACY_DAYS[first_lessons.index(lesson_id)]
        previous_points = getattr(legacy, day) or 0
        setattr(legacy, day, points)
    legacy.total += points - previous_points
    legacy.updated_at = utc_now()
    await db.commit()


async def set_schedule(db: AsyncSession, group_id: int, lesson_id: int, ends: datetime, due: datetime):
    valid = await db.scalar(select(exists().where(
        Group.id == group_id, Group.block_id == Lesson.block_id,
        Lesson.id == lesson_id, Group.block_id.in_(TRAINING_BLOCKS),
    )))
    if not valid:
        raise HTTPException(404, "Группа и занятие должны принадлежать одному учебному блоку")
    if due < ends:
        raise HTTPException(422, "Срок сдачи теста должен быть после окончания занятия")
    await db.execute(insert(GroupLessonSchedule).values(
        group_id=group_id, lesson_id=lesson_id, ends_at=ends, homework_due_at=due,
    ).on_conflict_do_update(
        index_elements=[GroupLessonSchedule.group_id, GroupLessonSchedule.lesson_id],
        set_={"ends_at": ends, "homework_due_at": due},
    ))
    await db.commit()
