from fastapi import APIRouter, Request, Depends
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.templating import Jinja2Templates

from app.db import get_session
from app.models import Student
from app.auth import login_required

templates = Jinja2Templates(directory="app/templates")

directions_router = APIRouter(prefix="/directions", tags=["directions"])

@directions_router.get("", name="directions.list")
@login_required
async def directions(request: Request, session: AsyncSession = Depends(get_session)):
    result = await session.execute(
        select(
            Student.institute,
            func.count(Student.user_id).label("total")
        ).group_by(Student.institute)
    )

    rows = result.all()

    by_direction = [
        {
            "institute": institute,
            "total": total
        }
        for institute, total in rows
        if institute
    ]

    total_registrations = sum(d["total"] for d in by_direction)

    stats = {
        "summary": {
            "total_registrations": total_registrations
        },
        "by_direction": by_direction
    }

    return templates.TemplateResponse(
        name="directions.html",
        context={
            "request": request,
            "stats": stats
        },
        request=request
    )
