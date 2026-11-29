from fastapi import APIRouter, Depends, Query, Request, HTTPException
from fastapi.responses import Response
from sqlalchemy import select, func
from dataclasses import dataclass
from typing import Dict, List
from fastapi.templating import Jinja2Templates
from app.auth import login_required, require_staff
from collections import defaultdict
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import Mentor, MentorGroup, Group, Student, StudentBlockScore, StudentGroup, Lesson, TestAttempt
from app.db import get_session


mentors_router = APIRouter(
    prefix="/mentors",
    tags=["mentors"]
)

templates = Jinja2Templates(directory="app/templates")


# ================================================================
# ОБЩЕЕ
# ================================================================

@dataclass
class MentorDTO:
    full_name: str

    @property
    def short_name(self) -> str:
        parts = self.full_name.split()
        if len(parts) >= 2:
            return f"{parts[0]} {parts[1]}"
        return self.full_name


# ================================================================
# БЛОК 1
# ================================================================

@mentors_router.get("/")
@login_required
async def mentors_monitoring(request: Request):
    return templates.TemplateResponse(name="mentors_monitoring_1.html", context={"request": request},request=request)


@mentors_router.get("/block/1/group/{group_id}")
@login_required
async def mentor_pair_detail(request: Request, group_id: int):
    return templates.TemplateResponse(
        name="mentor_pair_detail_1.html",
        context={"request": request, "group_id": group_id},
        request=request
    )


@mentors_router.get("/block/1/pairs")
@login_required
async def mentors_overview(
    request: Request,
    db: AsyncSession = Depends(get_session)
):
    block_id = 1
    stmt = (
        select(
            Mentor.full_name,
            Mentor.available_day,
        )
        .join(MentorGroup, Mentor.user_id == MentorGroup.mentor_id)
        .join(Group, Group.id == MentorGroup.group_id)
        .where(Group.block_id == block_id)
    )

    result = await db.execute(stmt)
    rows = result.all()

    day_map = {
        "вторник": "tuesday",
        "среда":   "wednesday",
        "четверг": "thursday",
    }

    days: Dict[str, List[MentorDTO]] = {
        "tuesday": [],
        "wednesday": [],
        "thursday": []
    }

    for row in rows:
        if not row.available_day:
            continue
        raw_day = row.available_day.lower()
        day = day_map.get(raw_day)
        if not day:
            continue
        days[day].append(MentorDTO(full_name=row.full_name))

    pairs_by_day: Dict[str, List[dict]] = {
        "tuesday": [],
        "wednesday": [],
        "thursday": []
    }

    pair_id = 1
    for day, mentors in days.items():
        for i in range(0, len(mentors), 2):
            if i + 1 < len(mentors):
                m1 = mentors[i]
                m2 = mentors[i + 1]
                pairs_by_day[day].append({
                    "id": pair_id,
                    "name": f"{m1.short_name} - {m2.short_name}"
                })
                pair_id += 1

    return pairs_by_day


@mentors_router.get("/block/1/group/{group_id}/mentors", dependencies=[Depends(require_staff)])
async def get_group_mentors(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    result = await db.execute(
        select(
            Mentor.user_id,
            Mentor.full_name,
            (Mentor.photo_data != None).label("has_photo"),
        )
        .join(MentorGroup, Mentor.user_id == MentorGroup.mentor_id)
        .where(MentorGroup.group_id == group_id)
    )

    rows = result.all()
    response = []
    for row in rows:
        parts = row.full_name.split()
        short_name = f"{parts[0]} {parts[1]}" if len(parts) >= 2 else row.full_name
        response.append({
            "mentor_id": row.user_id,
            "full_name": short_name,
            "photo_url": f"/mentors/{row.user_id}/photo" if row.has_photo else None
        })

    return response


@mentors_router.get("/block/1/group/{group_id}/students", dependencies=[Depends(require_staff)])
async def get_group_students(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    stmt = (
        select(
            Student.user_id,
            Student.full_name,
            Student.institute,
            Student.study_course,
            Student.study_group,
            Student.tg_link,
            StudentBlockScore.day1,
            StudentBlockScore.day2,
            StudentBlockScore.day3,
            func.coalesce(StudentBlockScore.total, 0).label("total"),
            func.coalesce(StudentBlockScore.characteristic, "").label("characteristic"),
            func.coalesce(StudentBlockScore.dropout, False).label("dropout"),
        )
        .join(StudentGroup, Student.user_id == StudentGroup.student_id)
        .outerjoin(
            StudentBlockScore,
            (StudentBlockScore.student_id == Student.user_id)
            & (StudentBlockScore.block_id == 1)
        )
        .where(
            StudentGroup.group_id == group_id,
            StudentGroup.block_id == 1
        )
        .order_by(Student.full_name)
    )

    result = await db.execute(stmt)
    rows = result.all()

    return [
        {
            "student_id": r.user_id,
            "full_name": r.full_name,
            "ikg": f"{r.institute or ''} {r.study_course or ''}-{r.study_group or ''}".strip(),
            "tg_link": r.tg_link,
            "day1": r.day1,
            "day2": r.day2,
            "day3": r.day3,
            "total": r.total,
            "characteristic": r.characteristic,
            "dropout": r.dropout,
        }
        for r in rows
    ]


@mentors_router.get("/block/1/group/{group_id}/tests", dependencies=[Depends(require_staff)])
async def get_group_tests(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    lesson_ids_subq = (
        select(Lesson.id)
        .where(Lesson.block_id == 1)
        .order_by(Lesson.id)
        .limit(3)
        .scalar_subquery()
    )

    result = await db.execute(
        select(
            Student.user_id,
            Student.full_name,
            Student.institute,
            Student.study_course,
            Student.study_group,
            Student.tg_link,
            TestAttempt.lesson_id
        )
        .join(StudentGroup, Student.user_id == StudentGroup.student_id)
        .outerjoin(
            TestAttempt,
            (TestAttempt.student_id == Student.user_id)
            & (TestAttempt.lesson_id.in_(lesson_ids_subq))
        )
        .where(
            StudentGroup.group_id == group_id,
            StudentGroup.block_id == 1
        )
    )

    rows = result.all()
    seen_lesson_ids = sorted({row.lesson_id for row in rows if row.lesson_id is not None})
    lesson_index_map = {lid: idx for idx, lid in enumerate(seen_lesson_ids)}

    students_map = {}
    for row in rows:
        sid = row.user_id
        if sid not in students_map:
            students_map[sid] = {
                "student_id": sid,
                "full_name": row.full_name,
                "ikg": f"{row.institute or ''} {row.study_course or ''}-{row.study_group or ''}".strip(),
                "tg_link": row.tg_link,
                "lesson1": False,
                "lesson2": False,
                "lesson3": False
            }
        if row.lesson_id is not None:
            index = lesson_index_map.get(row.lesson_id)
            if index is not None:
                students_map[sid][f"lesson{index + 1}"] = True

    return list(students_map.values())


# ================================================================
# БЛОК 2
# ================================================================

@mentors_router.get("/block/2")
@login_required
async def mentors_monitoring_block2(request: Request):
    return templates.TemplateResponse(name="mentors_monitoring_2.html", context={"request": request},request=request)


@mentors_router.get("/block/2/group/{group_id}")
@login_required
async def mentor_block2_pair_detail(request: Request, group_id: int):
    return templates.TemplateResponse(
        name="mentor_pair_detail_2.html",
        context={"request": request, "group_id": group_id},
        request=request
    )


@mentors_router.get("/block/2/pairs")
@login_required
async def mentors_block2_pairs(
    request: Request,
    db: AsyncSession = Depends(get_session)
):
    block_id = 2
    stmt = (
        select(
            Mentor.full_name,
            Mentor.block2_day,
            MentorGroup.group_id,        # <-- берём реальный group_id
        )
        .join(MentorGroup, Mentor.user_id == MentorGroup.mentor_id)
        .join(Group, Group.id == MentorGroup.group_id)
        .where(Group.block_id == block_id)
    )

    result = await db.execute(stmt)
    rows = result.all()

    day_map = {
        "вторник": "tuesday",
        "среда":   "wednesday",
        "четверг": "thursday",
    }

    # day -> list of (group_id, MentorDTO)
    days: Dict[str, List[tuple]] = {
        "tuesday": [],
        "wednesday": [],
        "thursday": []
    }

    for row in rows:
        if not row.block2_day:
            continue
        day = day_map.get(row.block2_day.lower())
        if not day:
            continue
        days[day].append((row.group_id, MentorDTO(full_name=row.full_name)))

    pairs_by_day: Dict[str, List[dict]] = {
        "tuesday": [],
        "wednesday": [],
        "thursday": []
    }

    for day, entries in days.items():
        # группируем по group_id — у каждой группы 2 наставника
        from collections import defaultdict
        groups: Dict[int, List[MentorDTO]] = defaultdict(list)
        for group_id, mentor in entries:
            groups[group_id].append(mentor)

        for group_id, mentors in groups.items():
            if len(mentors) >= 2:
                name = f"{mentors[0].short_name} - {mentors[1].short_name}"
            elif len(mentors) == 1:
                name = mentors[0].short_name
            else:
                continue

            pairs_by_day[day].append({
                "id": group_id,   # <-- реальный group_id из БД
                "name": name
            })

    return pairs_by_day


@mentors_router.get("/block/2/group/{group_id}/mentors", dependencies=[Depends(require_staff)])
async def get_block2_group_mentors(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    result = await db.execute(
        select(
            Mentor.user_id,
            Mentor.full_name,
            (Mentor.photo_data != None).label("has_photo"),
        )
        .join(MentorGroup, Mentor.user_id == MentorGroup.mentor_id)
        .where(MentorGroup.group_id == group_id)
    )

    rows = result.all()
    response = []
    for row in rows:
        parts = row.full_name.split()
        short_name = f"{parts[0]} {parts[1]}" if len(parts) >= 2 else row.full_name
        response.append({
            "mentor_id": row.user_id,
            "full_name": short_name,
            "photo_url": f"/mentors/{row.user_id}/photo" if row.has_photo else None
        })

    return response


@mentors_router.get("/block/2/group/{group_id}/students", dependencies=[Depends(require_staff)])
async def get_block2_group_students(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    stmt = (
        select(
            Student.user_id,
            Student.full_name,
            Student.institute,
            Student.study_course,
            Student.study_group,
            Student.tg_link,
            StudentBlockScore.day1,
            StudentBlockScore.day2,
            StudentBlockScore.day3,
            func.coalesce(StudentBlockScore.total, 0).label("total"),
            func.coalesce(StudentBlockScore.characteristic, "").label("characteristic"),
            func.coalesce(StudentBlockScore.dropout, False).label("dropout"),
        )
        .join(StudentGroup, Student.user_id == StudentGroup.student_id)
        .outerjoin(
            StudentBlockScore,
            (StudentBlockScore.student_id == Student.user_id)
            & (StudentBlockScore.block_id == 2)
        )
        .where(
            StudentGroup.group_id == group_id,
            StudentGroup.block_id == 2
        )
        .order_by(Student.full_name)
    )

    result = await db.execute(stmt)
    rows = result.all()

    return [
        {
            "student_id": r.user_id,
            "full_name": r.full_name,
            "ikg": f"{r.institute or ''} {r.study_course or ''}-{r.study_group or ''}".strip(),
            "tg_link": r.tg_link,
            "day1": r.day1,
            "day2": r.day2,
            "day3": r.day3,
            "total": r.total,
            "characteristic": r.characteristic,
            "dropout": r.dropout,
        }
        for r in rows
    ]

@mentors_router.get("/block/2/group/{group_id}/tests", dependencies=[Depends(require_staff)])
async def get_block2_group_tests(
    group_id: int,
    db: AsyncSession = Depends(get_session)
):
    lesson_ids_subq = (
        select(Lesson.id)
        .where(Lesson.block_id == 2)
        .order_by(Lesson.id)
        .limit(3)
        .scalar_subquery()
    )

    result = await db.execute(
        select(
            Student.user_id,
            Student.full_name,
            Student.institute,
            Student.study_course,
            Student.study_group,
            Student.tg_link,
            TestAttempt.lesson_id
        )
        .join(StudentGroup, Student.user_id == StudentGroup.student_id)
        .outerjoin(
            TestAttempt,
            (TestAttempt.student_id == Student.user_id)
            & (TestAttempt.lesson_id.in_(lesson_ids_subq))
        )
        .where(
            StudentGroup.group_id == group_id,
            StudentGroup.block_id == 2
        )
    )

    rows = result.all()
    seen_lesson_ids = sorted({row.lesson_id for row in rows if row.lesson_id is not None})
    lesson_index_map = {lid: idx for idx, lid in enumerate(seen_lesson_ids)}

    students_map = {}
    for row in rows:
        sid = row.user_id
        if sid not in students_map:
            students_map[sid] = {
                "student_id": sid,
                "full_name": row.full_name,
                "ikg": f"{row.institute or ''} {row.study_course or ''}-{row.study_group or ''}".strip(),
                "tg_link": row.tg_link,
                "lesson1": False,
                "lesson2": False,
                "lesson3": False
            }
        if row.lesson_id is not None:
            index = lesson_index_map.get(row.lesson_id)
            if index is not None:
                students_map[sid][f"lesson{index + 1}"] = True

    return list(students_map.values())


# ================================================================
# ОБЩИЕ (фото — один эндпоинт для обоих блоков)
# ================================================================

@mentors_router.get("/{mentor_id}/photo", dependencies=[Depends(require_staff)])
async def get_mentor_photo(
    mentor_id: int,
    db: AsyncSession = Depends(get_session)
):
    result = await db.execute(
        select(Mentor.photo_data, Mentor.photo_mime)
        .where(Mentor.user_id == mentor_id)
    )
    row = result.one_or_none()

    if not row or not row.photo_data:
        return Response(status_code=404)

    return Response(
        content=row.photo_data,
        media_type=row.photo_mime
    )
