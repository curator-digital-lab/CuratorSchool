from enum import StrEnum
from cachetools import TTLCache

from fastapi import APIRouter, Request, Depends, Query
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models import StudentBlockScore, Student
from app.config import INSTITUTE_MAP, InstituteEnum, RATING_UPDATE_TIME
from app.auth import login_required, require_staff

rating_router = APIRouter(
    tags=['Рейтинг']
)
templates = Jinja2Templates(directory="app/templates")

student_rating_cache = TTLCache(maxsize=len(InstituteEnum.__members__) + 1, ttl=RATING_UPDATE_TIME)


def make_cache_key(institute: InstituteEnum | None):
    return institute.value if institute else "all"


# ================================ SCHEMAS ================================ #

class InstituteEnumSchema(StrEnum):
    IPGS = 'ИПГС'
    IGES = 'ИГЭС'
    ICTMS = 'ИЦТМС'
    IAG = 'ИАГ'
    IEUKSN = 'ИЭУКСН'
    IIESM = 'ИИЭСМ'
    MF = 'МФ'


class StudentRatingSchema(BaseModel):
    id: int = Field(description='id студента')
    full_name: str
    institute: InstituteEnumSchema | None
    tg_link: str | None
    score: int


def rating_institute(value: str | None) -> InstituteEnumSchema | None:
    try:
        return InstituteEnumSchema(value)
    except ValueError:
        label = INSTITUTE_MAP.get(value)
        return InstituteEnumSchema(label) if label else None


# ================================ ROUTES-FRONT ================================ #

@rating_router.get("/rating", include_in_schema=False)
@login_required
async def rating_pervakov(request: Request):
    return templates.TemplateResponse(name="rating.html", context={"request": request}, request=request)


# ================================ ROUTES-SERVER ================================ #
@rating_router.get(
    '/student-rating',
    summary='Рейтинг по баллам для организаторов',
    dependencies=[Depends(require_staff)],
    response_model=list[StudentRatingSchema]
)
async def student_rating(
        institute: InstituteEnum | None = Query(
            default=None,
            description='Передавайте параметр если хотите рейтинг по институту, '
                        'если параметр не передан - берем рейтинг по всем институтам'
        ),
        session: AsyncSession = Depends(get_session),
) -> list[StudentRatingSchema]:
    key = make_cache_key(institute)
    if key in student_rating_cache:
        return student_rating_cache[key]

    stmt = (
        select(
            Student.user_id,
            Student.full_name,
            Student.institute,
            Student.tg_link,
            func.coalesce(func.sum(StudentBlockScore.total), 0).label("score")
        )
        .join(StudentBlockScore, Student.user_id == StudentBlockScore.student_id, isouter=True)
        .group_by(Student.user_id)
        .order_by(func.coalesce(func.sum(StudentBlockScore.total), 0).desc())
    )
    if institute:
        stmt = stmt.where(Student.institute.in_((institute.value, INSTITUTE_MAP[institute.value])))

    result = await session.execute(stmt)
    students = result.all()

    response = [
        StudentRatingSchema(
            id=student.user_id,
            full_name=student.full_name,
            institute=rating_institute(student.institute),
            tg_link=student.tg_link,
            score=student.score,
        )
        for student in students
    ]

    student_rating_cache[key] = response
    return response
