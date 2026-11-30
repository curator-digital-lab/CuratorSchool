from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints
from sqlalchemy import and_, select

from app.auth import STAFF_ROLES, require_staff, require_user, session_user, utc_now
from app.models import (
    Group, GroupLessonSchedule, Lesson, LessonAttendance, LessonTest, Mentor, MentorGroup, Student, StudentBlockScore,
    StudentStateEnum, TestAnswer, TestAttempt, User, UserRoleEnum,
)
from app.routes.accounts import CSRF, Db, account_page, landing, redirect
from app.routes.rating import student_rating_cache
from app.services.academy import (
    LEGACY_DAYS, TRAINING_BLOCKS, StreakStatus, available_mentors, enrollments, load_progress, lock_student, mark_attendance,
    restore_streak, set_schedule, student_calendar, student_progress,
)

academy_router = APIRouter(tags=["Обучение"])
SCHOOL_TIMEZONE = ZoneInfo("Europe/Moscow")
Points = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
Answer = Annotated[str, StringConstraints(min_length=1, max_length=4000, pattern=r"^[^\x00]+$")]


class AttendanceInput(BaseModel):
    points: Points


class ScheduleInput(BaseModel):
    ends_at: AwareDatetime
    homework_due_at: AwareDatetime


class TestSubmission(BaseModel):
    answers: Annotated[dict[int, Answer], Field(min_length=1)]


class RankingRow(BaseModel):
    rank: int
    student_id: int
    full_name: str
    streak_length: int


async def require_student(user: Annotated[User, Depends(require_user)]) -> User:
    if user.role != UserRoleEnum.student:
        raise HTTPException(403, "Доступ только для учеников")
    return user


async def require_mentor(user: Annotated[User, Depends(require_user)]) -> User:
    if user.role != UserRoleEnum.mentor:
        raise HTTPException(403, "Доступ только для наставников")
    return user


StudentUser = Annotated[User, Depends(require_student)]
MentorUser = Annotated[User, Depends(require_mentor)]
VerifiedUser = Annotated[User, Depends(require_user)]


@academy_router.get("/account", include_in_schema=False)
async def cabinet(request: Request, db: Db):
    user = await session_user(request, db)
    if not user:
        return redirect("/directions" if request.session.get("is_admin") else "/login")
    if not user.email_verified_at:
        return landing(user)
    progress = None
    profile = None
    mentor_name = None
    teams = {}
    if user.role == UserRoleEnum.student:
        profile = (await db.execute(
            select(Student.full_name, Student.institute, Student.study_course, Student.study_group)
            .where(Student.user_id == user.id)
        )).one_or_none()
        if profile:
            enrollment = enrollments()
            teams = dict((await db.execute(
                select(enrollment.c.block_id, Group.name)
                .join(Group, Group.id == enrollment.c.group_id)
                .where(enrollment.c.student_id == user.id)
            )).all())
        progress = await student_progress(db, user.id)
    elif user.role == UserRoleEnum.mentor:
        mentor_name = await db.scalar(select(Mentor.full_name).where(Mentor.user_id == user.id))
    return account_page(
        request, "cabinet", user=user, progress=progress, profile=profile, mentor_name=mentor_name,
        teams=teams, blocks=TRAINING_BLOCKS,
        is_staff=user.role in STAFF_ROLES, school_tz=SCHOOL_TIMEZONE, error=request.session.pop("account_error", None),
    )


@academy_router.get("/api/streak/me")
async def my_streak(user: StudentUser, db: Db) -> StreakStatus:
    return (await student_progress(db, user.id)).streak


@academy_router.post("/api/streak/restore/{lesson_id}", dependencies=CSRF)
async def restore(lesson_id: int, user: StudentUser, db: Db) -> StreakStatus:
    return await restore_streak(db, user.id, lesson_id)


@academy_router.post("/account/streak/restore/{lesson_id}", dependencies=CSRF, include_in_schema=False)
async def restore_from_cabinet(lesson_id: int, user: StudentUser, db: Db):
    await restore_streak(db, user.id, lesson_id)
    return redirect("/account")


async def streak_ranking(db: Db) -> list[RankingRow]:
    students = (await db.execute(select(Student.user_id, Student.full_name).join(User).where(
        User.is_active.is_(True), User.email_verified_at.is_not(None), User.role == UserRoleEnum.student,
        Student.state.is_distinct_from(StudentStateEnum.left),
    ))).all()
    progress = await load_progress(db)
    rows = [
        (progress[student_id].streak.length if student_id in progress else 0, name, student_id)
        for student_id, name in students
    ]
    rows.sort(key=lambda row: (-row[0], row[1].casefold(), row[2]))
    ranked = []
    rank = 0
    previous_length = None
    for index, (length, name, student_id) in enumerate(rows, start=1):
        if length != previous_length:
            rank = index
        ranked.append(RankingRow(rank=rank, student_id=student_id, full_name=name, streak_length=length))
        previous_length = length
    return ranked


@academy_router.get("/api/streak/ranking")
async def ranking(_user: VerifiedUser, db: Db) -> list[RankingRow]:
    return await streak_ranking(db)


@academy_router.get("/streak/ranking", include_in_schema=False)
async def ranking_page(request: Request, _user: VerifiedUser, db: Db):
    return account_page(request, "ranking", rows=await streak_ranking(db))


def question_options(options) -> list[tuple[str, str]]:
    if isinstance(options, dict) and isinstance(options.get("options"), list):
        options = options["options"]
    if isinstance(options, list) and all(isinstance(item, str) for item in options):
        return [(item, item) for item in options]
    if isinstance(options, dict) and all(isinstance(item, str) for item in options.values()):
        return list(options.items())
    return []


async def test_questions(db: Db, student_id: int, lesson_id: int) -> tuple[Lesson, list[LessonTest]]:
    calendar = student_calendar()
    row = (await db.execute(
        select(Lesson, calendar.c.ends_at).join(calendar, calendar.c.lesson_id == Lesson.id)
        .where(calendar.c.student_id == student_id, Lesson.id == lesson_id, calendar.c.ends_at.is_not(None))
    )).one_or_none()
    if not row:
        raise HTTPException(404, "Занятие отсутствует в расписании ученика")
    lesson, ends_at = row
    if ends_at > utc_now():
        raise HTTPException(409, "Тест откроется после занятия")
    questions = (await db.scalars(select(LessonTest).where(LessonTest.lesson_id == lesson_id).order_by(LessonTest.id))).all()
    if not questions:
        raise HTTPException(404, "У занятия нет домашнего теста")
    return lesson, list(questions)


async def test_already_submitted(db: Db, student_id: int, lesson_id: int) -> bool:
    return bool(await db.scalar(select(TestAttempt.id).where(
        TestAttempt.student_id == student_id, TestAttempt.lesson_id == lesson_id, TestAttempt.finished_at.is_not(None),
    ).limit(1)))


async def submit_test(db: Db, student_id: int, lesson_id: int, submission: TestSubmission):
    await lock_student(db, student_id)
    _, questions = await test_questions(db, student_id, lesson_id)
    if await test_already_submitted(db, student_id, lesson_id):
        return
    if submission.answers.keys() != {question.id for question in questions}:
        raise HTTPException(422, "Ответьте на все вопросы теста")
    answers = []
    for question in questions:
        answer = submission.answers[question.id]
        options = dict(question_options(question.options))
        if options and answer not in options:
            raise HTTPException(422, "Выберите один из предложенных вариантов ответа")
        if not options:
            answer = answer.strip()
            if not answer:
                raise HTTPException(422, "Ответьте на все вопросы теста")
        label = options.get(answer, answer)
        correct = question.correct_answer.strip().casefold()
        is_correct = correct in (answer.strip().casefold(), label.strip().casefold())
        answers.append(TestAnswer(question_id=question.id, selected_answer=answer, is_correct=is_correct))
    now = utc_now()
    db.add(TestAttempt(
        student_id=student_id, lesson_id=lesson_id, started_at=now, finished_at=now,
        score=sum(answer.is_correct for answer in answers), max_score=len(answers), answers=answers,
    ))
    await db.commit()


def public_questions(questions: list[LessonTest]):
    return [{"id": question.id, "text": question.question, "options": question_options(question.options)} for question in questions]


@academy_router.get("/api/lessons/{lesson_id}/test")
async def homework(lesson_id: int, user: StudentUser, db: Db):
    lesson, questions = await test_questions(db, user.id, lesson_id)
    return {"lesson_id": lesson.id, "title": lesson.title, "questions": public_questions(questions),
            "submitted": await test_already_submitted(db, user.id, lesson_id)}


@academy_router.put("/api/lessons/{lesson_id}/test", dependencies=CSRF, status_code=204)
async def homework_submission(lesson_id: int, user: StudentUser, db: Db, submission: TestSubmission):
    await submit_test(db, user.id, lesson_id, submission)
    return Response(status_code=204)


@academy_router.get("/account/lessons/{lesson_id}/test", include_in_schema=False)
async def homework_page(lesson_id: int, request: Request, user: StudentUser, db: Db):
    lesson, questions = await test_questions(db, user.id, lesson_id)
    title = lesson.title
    submitted = await test_already_submitted(db, user.id, lesson_id)
    return account_page(request, "test", lesson_id=lesson_id, title=title,
                        questions=public_questions(questions), submitted=submitted)


@academy_router.post("/account/lessons/{lesson_id}/test", dependencies=CSRF, include_in_schema=False)
async def homework_submit_from_cabinet(lesson_id: int, request: Request, user: StudentUser, db: Db):
    form = await request.form()
    try:
        submission = TestSubmission(answers={key[7:]: value for key, value in form.items() if key.startswith("answer_")})
    except ValueError:
        raise HTTPException(422, "Проверьте ответы на вопросы") from None
    await submit_test(db, user.id, lesson_id, submission)
    return redirect("/account")


@academy_router.put("/api/mentor/groups/{group_id}/lessons/{lesson_id}/attendance/{student_id}",
                    dependencies=CSRF, status_code=204)
async def attendance_update(group_id: int, lesson_id: int, student_id: int, user: MentorUser, db: Db, mark: AttendanceInput):
    await mark_attendance(db, user.id, group_id, lesson_id, student_id, mark.points)
    student_rating_cache.clear()
    return Response(status_code=204)


@academy_router.get("/account/attendance", include_in_schema=False)
async def attendance_page(request: Request, user: MentorUser, db: Db, group_id: int | None = None, lesson_id: int | None = None):
    groups = (await db.scalars(select(Group).join(MentorGroup).where(
        MentorGroup.mentor_id == user.id, Group.block_id.in_(TRAINING_BLOCKS),
    ).distinct().order_by(Group.block_id, Group.id))).all()
    group = next((group for group in groups if group.id == group_id), None)
    if not group and group_id is not None:
        raise HTTPException(404, "Группа не найдена")
    group = group or next(iter(groups), None)
    lessons = []
    students = []
    selected = None
    if group:
        lessons = (await db.execute(
            select(Lesson, GroupLessonSchedule).outerjoin(GroupLessonSchedule, and_(
                GroupLessonSchedule.group_id == group.id, GroupLessonSchedule.lesson_id == Lesson.id,
            ))
            .where(Lesson.block_id == group.block_id)
            .order_by(GroupLessonSchedule.ends_at.nulls_last(), Lesson.id)
        )).all()
        selected = next((row for row in lessons if row.Lesson.id == lesson_id), None)
        if not selected and lesson_id is not None:
            raise HTTPException(404, "Занятие не найдено")
        selected = selected or next(iter(lessons), None)
        current_lesson = selected.Lesson.id if selected else None
        first_lessons = sorted(row.Lesson.id for row in lessons)[:len(LEGACY_DAYS)]
        day = LEGACY_DAYS[first_lessons.index(current_lesson)] if current_lesson in first_lessons else None
        enrollment = enrollments()
        rows = await db.execute(
            select(Student.user_id, Student.full_name, LessonAttendance.points, StudentBlockScore)
            .join(enrollment, enrollment.c.student_id == Student.user_id)
            .outerjoin(LessonAttendance, and_(
                LessonAttendance.student_id == Student.user_id, LessonAttendance.lesson_id == current_lesson,
            ))
            .outerjoin(StudentBlockScore, and_(
                StudentBlockScore.student_id == Student.user_id, StudentBlockScore.block_id == group.block_id,
            ))
            .where(enrollment.c.group_id == group.id).order_by(Student.full_name)
        )
        for student_id, name, points, legacy in rows:
            if points is None and day and legacy:
                points = getattr(legacy, day)
            students.append({"id": student_id, "name": name, "points": points})
    schedule = selected.GroupLessonSchedule if selected else None
    return account_page(
        request, "attendance", groups=groups, group=group, lessons=lessons, selected=selected,
        students=students, schedule=schedule, can_mark=bool(schedule and schedule.ends_at <= utc_now()),
    )


@academy_router.post("/account/attendance", dependencies=CSRF, include_in_schema=False)
async def attendance_form(user: MentorUser, db: Db, group_id: Annotated[int, Form()],
                          lesson_id: Annotated[int, Form()], student_id: Annotated[int, Form()],
                          points: Annotated[int, Form(ge=0, le=2**31 - 1)]):
    await mark_attendance(db, user.id, group_id, lesson_id, student_id, points)
    student_rating_cache.clear()
    return redirect(f"/account/attendance?group_id={group_id}&lesson_id={lesson_id}")


@academy_router.put("/api/academy/groups/{group_id}/lessons/{lesson_id}/schedule",
                    dependencies=[Depends(require_staff), *CSRF], status_code=204)
async def schedule_update(group_id: int, lesson_id: int, db: Db, schedule: ScheduleInput):
    await set_schedule(db, group_id, lesson_id, schedule.ends_at, schedule.homework_due_at)
    return Response(status_code=204)


@academy_router.get("/academy/schedule", dependencies=[Depends(require_staff)], include_in_schema=False)
async def schedule_page(request: Request, db: Db, group_id: int | None = None):
    groups = (await db.scalars(select(Group).where(Group.block_id.in_(TRAINING_BLOCKS)).order_by(Group.block_id, Group.id))).all()
    group = next((item for item in groups if item.id == group_id), None)
    if not group and group_id is not None:
        raise HTTPException(404, "Группа не найдена")
    group = group or next(iter(groups), None)
    schedules = []
    mentors = []
    assigned = set()
    if group:
        schedules = (await db.execute(select(Lesson, GroupLessonSchedule).outerjoin(GroupLessonSchedule, and_(
            GroupLessonSchedule.lesson_id == Lesson.id, GroupLessonSchedule.group_id == group.id,
        )).where(Lesson.block_id == group.block_id).order_by(Lesson.id))).all()
        mentors = (await db.execute(available_mentors().order_by(Mentor.full_name, Mentor.user_id))).all()
        assigned = set(await db.scalars(select(MentorGroup.mentor_id).where(MentorGroup.group_id == group.id)))
    return account_page(
        request, "schedule", groups=groups, group=group, schedules=schedules, school_tz=SCHOOL_TIMEZONE,
        mentors=mentors, assigned_mentors=assigned,
        mentor_settings_saved=request.query_params.get("mentors") == "saved",
    )


@academy_router.post("/academy/schedule/mentors", dependencies=[Depends(require_staff), *CSRF], include_in_schema=False)
async def schedule_mentors(
    db: Db, group_id: Annotated[int, Form()], mentor_ids: Annotated[list[int] | None, Form()] = None,
):
    group = await db.scalar(select(Group).where(Group.id == group_id, Group.block_id.in_(TRAINING_BLOCKS)).with_for_update())
    if not group:
        raise HTTPException(404, "Группа не найдена")
    selected = set(mentor_ids or [])
    valid = set(await db.scalars(available_mentors().where(Mentor.user_id.in_(selected))))
    if valid != selected:
        raise HTTPException(422, "Выберите действующих наставников из списка")
    previous = (await db.scalars(select(MentorGroup).where(MentorGroup.group_id == group.id))).all()
    assigned = set()
    for item in previous:
        if item.mentor_id in selected and item.mentor_id not in assigned:
            assigned.add(item.mentor_id)
        else:
            await db.delete(item)
    db.add_all([MentorGroup(group_id=group.id, mentor_id=mentor_id) for mentor_id in selected - assigned])
    await db.commit()
    return redirect(f"/academy/schedule?group_id={group_id}&mentors=saved")


@academy_router.post("/academy/schedule", dependencies=[Depends(require_staff), *CSRF], include_in_schema=False)
async def schedule_form(db: Db, group_id: Annotated[int, Form()], lesson_id: Annotated[int, Form()],
                        ends_at: Annotated[datetime, Form()], homework_due_at: Annotated[datetime, Form()]):
    ends = ends_at if ends_at.tzinfo else ends_at.replace(tzinfo=SCHOOL_TIMEZONE)
    due = homework_due_at if homework_due_at.tzinfo else homework_due_at.replace(tzinfo=SCHOOL_TIMEZONE)
    await set_schedule(db, group_id, lesson_id, ends, due)
    return redirect(f"/academy/schedule?group_id={group_id}")
