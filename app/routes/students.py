from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Request, Depends, Form, Query, HTTPException
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, func, desc
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.responses import JSONResponse, RedirectResponse, Response

from app.auth import csrf_token, login_required, require_csrf, require_staff
from app.config import INSTITUTE_MAP, InstituteEnum
from app.db import get_session
from app.models import Block, Group, Lesson, Mentor, MentorGroup, Student, StudentBlockScore, StudentGroup, TestAttempt
from app.routes.rating import student_rating_cache
from app.services.academy import TRAINING_BLOCKS, available_mentors, enrollments, remember_ended_lessons

students_router = APIRouter(
    prefix="/students",
    tags=["Students"]
)

templates = Jinja2Templates(directory="app/templates")
INSTITUTES = tuple(INSTITUTE_MAP[institute.value] for institute in InstituteEnum)


@students_router.get("/", name="students.list")
@login_required
async def list_students(
    request: Request,
    institute: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
    created_group: int | None = Query(None, ge=1),
):
    query = select(
        Student.user_id, Student.full_name, Student.institute, Student.study_course, Student.study_group,
        Student.vk_link, Student.tg_link,
    ).order_by(Student.full_name)
    enrollment = enrollments()
    team_query = (
        select(enrollment.c.student_id, enrollment.c.block_id, Group.name)
        .select_from(enrollment)
        .join(Group, Group.id == enrollment.c.group_id)
    )
    if institute:
        query = query.where(Student.institute == institute)
        team_query = team_query.join(Student, Student.user_id == enrollment.c.student_id).where(Student.institute == institute)
    students = (await session.execute(query)).all()
    teams = {
        (student_id, block_id): name
        for student_id, block_id, name in (await session.execute(team_query))
    }
    available_blocks = (await session.scalars(
        select(Block.id).where(Block.id.in_(TRAINING_BLOCKS)).order_by(Block.id)
    )).all()
    mentors = (await session.execute(available_mentors().order_by(Mentor.full_name, Mentor.user_id))).all()

    data = [
        {
            "id": s.user_id,
            "full_name": s.full_name,
            "group": " ".join(filter(None, (
                s.institute,
                "-".join(str(value) for value in (s.study_course, s.study_group) if value is not None),
            ))) or "—",
            "vk_link": s.vk_link or "",
            "tg_link": s.tg_link or "",
            "teams": [{"block": block, "name": teams.get((s.user_id, block))} for block in TRAINING_BLOCKS],
        }
        for s in students
    ]

    return templates.TemplateResponse(
        name="students.html",
        context={
            "request": request,
            "students": data,
            "available_blocks": available_blocks,
            "mentors": mentors,
            "current_institute": institute or "",
            "team_status": request.query_params.get("team"),
            "created_group": created_group,
            "csrf": csrf_token(request),
        },
        request=request
    )


@students_router.post("/teams", dependencies=[Depends(require_staff), Depends(require_csrf)], include_in_schema=False)
async def create_team(
    name: Annotated[str, Form(max_length=100)],
    block_id: Annotated[int, Form()],
    session: AsyncSession = Depends(get_session),
    institute_filter: Annotated[str, Form(max_length=255)] = "",
    mentor_id: Annotated[int, Form(ge=0)] = 0,
):
    name = " ".join(name.split())
    params = {"institute": institute_filter} if institute_filter else {}
    if not name or not name.isprintable():
        params["team"] = "invalid"
    elif block_id not in TRAINING_BLOCKS or not await session.scalar(
        select(Block.id).where(Block.id == block_id).with_for_update()
    ):
        params["team"] = "block"
    elif mentor_id and not await session.scalar(available_mentors().where(Mentor.user_id == mentor_id)):
        params["team"] = "mentor"
    else:
        names = await session.scalars(select(Group.name).where(Group.block_id == block_id))
        normalized = name.casefold()
        if any(" ".join(existing.split()).casefold() == normalized for existing in names):
            params["team"] = "duplicate"
        else:
            group = Group(name=name, block_id=block_id)
            if mentor_id:
                group.mentor_groups = [MentorGroup(mentor_id=mentor_id)]
            session.add(group)
            await session.commit()
            params["team"] = "created"
            params["created_group"] = str(group.id)
    return RedirectResponse("/students/?" + urlencode(params), status_code=303)


@students_router.get("/stats/teams")
@login_required
async def team_stats(
    request: Request,
    institute: str | None = Query(None),
    session: AsyncSession = Depends(get_session),
):
    enrollment = enrollments()
    total = func.count(enrollment.c.student_id)
    query = (
        select(Group.name, Group.block_id, total)
        .select_from(enrollment)
        .join(Group, Group.id == enrollment.c.group_id)
        .group_by(Group.id, Group.name, Group.block_id)
        .order_by(total.desc(), Group.block_id, Group.name, Group.id)
    )
    if institute:
        query = query.join(Student, Student.user_id == enrollment.c.student_id).where(Student.institute == institute)
    else:
        query = query.limit(5)
    rows = (await session.execute(query)).all()
    return {
        "labels": [f"{name} · Блок {block}" for name, block, _ in rows],
        "values": [count for _, _, count in rows],
    }


@students_router.get("/stats/top-groups")
@login_required
async def top_groups_stats(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(
            func.concat(
                Student.institute, " ",
                Student.study_course, "-",
                Student.study_group
            ).label("group"),
            func.count(Student.user_id).label("total")
        )
        .where(Student.study_group.isnot(None))
        .group_by("group")
        .order_by(desc("total"))
        .limit(5)
    )
    rows = result.all()
    return JSONResponse({
        "labels": [r.group for r in rows],
        "values": [r.total for r in rows],
    })


@students_router.get("/stats/by-institute/{institute}")
@login_required
async def institute_groups_stats(
    request: Request,
    institute: str,
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(
            func.concat(
                Student.study_course, "-",
                Student.study_group
            ).label("group"),
            func.count(Student.user_id).label("total")
        )
        .where(Student.institute == institute)
        .where(Student.study_group.isnot(None))
        .group_by("group")
        .order_by(desc("total"))
    )
    rows = result.all()
    return JSONResponse({
        "labels": [r.group for r in rows],
        "values": [r.total for r in rows],
    })


async def _get_block_data(
    student_id: int,
    block_id: int,
    session: AsyncSession,
) -> tuple[StudentBlockScore | None, int]:
    """Возвращает (block_score, test_score) для конкретного блока."""
    block_score: StudentBlockScore | None = await session.scalar(
        select(StudentBlockScore).where(
            StudentBlockScore.student_id == student_id,
            StudentBlockScore.block_id == block_id,
        )
    )

    lesson_ids_subq = (
        select(Lesson.id).where(Lesson.block_id == block_id).scalar_subquery()
    )
    test_score: int = await session.scalar(
        select(func.coalesce(func.sum(TestAttempt.score), 0)).where(
            TestAttempt.student_id == student_id,
            TestAttempt.finished_at.is_not(None),
            TestAttempt.lesson_id.in_(lesson_ids_subq),
        )
    ) or 0

    return block_score, test_score


@students_router.get("/{student_id}")
@login_required
async def student_card(
    student_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    student: Student | None = await session.scalar(
        select(Student).where(Student.user_id == student_id)
    )
    if student is None:
        raise HTTPException(status_code=404, detail="Студент не найден")

    block1_score, block1_test_score = await _get_block_data(student_id, 1, session)
    block2_score, block2_test_score = await _get_block_data(student_id, 2, session)

    # back_url: сначала ?next=..., иначе /students
    next_url: str | None = request.query_params.get("next")
    if not next_url or not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url:
        next_url = "/students"

    photo_url: str | None = (
        f"/students/{student_id}/photo" if student.photo_data is not None else None
    )

    return templates.TemplateResponse(
        request,
        "student_cabinet.html",
        {
            "student": student,
            "block1_score": block1_score,
            "block1_test_score": block1_test_score,
            "block2_score": block2_score,
            "block2_test_score": block2_test_score,
            "photo_url": photo_url,
            "back_url": next_url,
        }
    )


async def placement_rows(student_id: int, session: AsyncSession) -> list[StudentGroup]:
    return list(await session.scalars(
        select(StudentGroup).where(
            StudentGroup.student_id == student_id,
            StudentGroup.block_id.in_(TRAINING_BLOCKS),
        ).order_by(StudentGroup.id.desc())
    ))


@students_router.get("/{student_id}/placement", include_in_schema=False)
@login_required
async def placement(
    student_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    student = await session.get(Student, student_id)
    if student is None:
        raise HTTPException(404, "Студент не найден")
    groups = (await session.scalars(
        select(Group).where(Group.block_id.in_(TRAINING_BLOCKS)).order_by(Group.name, Group.id)
    )).all()
    rows = await placement_rows(student_id, session)
    # Только последняя запись блока отражает текущее распределение.
    current_groups = {row.block_id: row.group_id for row in reversed(rows)}
    current_institute = student.institute
    if current_institute and current_institute not in INSTITUTES:
        current_institute = INSTITUTE_MAP.get(current_institute, current_institute)
    return templates.TemplateResponse(request, "student_placement.html", {
        "student": student,
        "institutes": INSTITUTES,
        "current_institute": current_institute,
        "blocks": TRAINING_BLOCKS,
        "groups": groups,
        "current_groups": current_groups,
        "csrf": csrf_token(request),
        "saved": request.query_params.get("saved") == "1",
    })


@students_router.post(
    "/{student_id}/placement",
    dependencies=[Depends(require_staff), Depends(require_csrf)],
    include_in_schema=False,
)
async def save_placement(
    student_id: int,
    block1_group: Annotated[int, Form(ge=0)],
    block2_group: Annotated[int, Form(ge=0)],
    session: AsyncSession = Depends(get_session),
    institute: Annotated[str, Form(max_length=255)] = "",
):
    student = await session.scalar(select(Student).where(Student.user_id == student_id).with_for_update())
    if student is None:
        raise HTTPException(404, "Студент не найден")
    if institute and institute not in INSTITUTES and institute != student.institute:
        raise HTTPException(422, "Выберите институт из списка")

    desired_groups = {1: block1_group or None, 2: block2_group or None}
    group_ids = [group_id for group_id in desired_groups.values() if group_id is not None]
    group_blocks = dict((await session.execute(
        select(Group.id, Group.block_id).where(Group.id.in_(group_ids))
    )).all())
    if any(group_id is not None and group_blocks.get(group_id) != block for block, group_id in desired_groups.items()):
        raise HTTPException(422, "Команда должна принадлежать выбранному блоку")

    student.institute = institute or None
    rows = await placement_rows(student_id, session)
    for block, group_id in desired_groups.items():
        assignments = [row for row in rows if row.block_id == block]
        if assignments:
            previous_group = assignments[0].group_id
            if previous_group is not None and previous_group != group_id:
                await remember_ended_lessons(session, student_id, previous_group)
            assignments[0].group_id = group_id
            for row in assignments[1:]:
                row.group_id = None
        elif group_id is not None:
            session.add(StudentGroup(student_id=student_id, block_id=block, group_id=group_id))
    await session.commit()
    student_rating_cache.clear()
    return RedirectResponse(f"/students/{student_id}/placement?saved=1", status_code=303)


@students_router.get("/{student_id}/photo", dependencies=[Depends(require_staff)])
async def student_photo(
    student_id: int,
    session: AsyncSession = Depends(get_session),
) -> Response:
    student: Student | None = await session.scalar(
        select(Student).where(Student.user_id == student_id)
    )
    if student is None or student.photo_data is None:
        raise HTTPException(status_code=404, detail="Фото не найдено")

    return Response(
        content=student.photo_data,
        media_type=student.photo_mime,
        headers={"Cache-Control": "private, no-store"},
    )
