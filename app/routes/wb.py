from fastapi import APIRouter, Request, Depends
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import joinedload
from app.auth import login_required
from app.db import get_session  # теперь должен возвращать AsyncSession
from app.models import Purchase, Product, User, Mentor, Student

wb_router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


@wb_router.get("/wb-curator")
@login_required
async def wb_curator(request: Request, ajax: int = 0, db: AsyncSession = Depends(get_session)):
    # Асинхронный запрос всех покупок с product и curator
    result_set = await db.execute(
        select(Purchase)
        .options(joinedload(Purchase.product), joinedload(Purchase.curator))
        .order_by(Purchase.created_at.desc())
    )
    purchases = result_set.scalars().all()

    if ajax:
        return JSONResponse({"count": len(purchases)})

    result = []
    for p in purchases:
        curator_name = "Неизвестно"
        if p.curator:
            # Асинхронные запросы к Mentor и Student
            mentor_res = await db.execute(select(Mentor).filter(Mentor.user_id == p.curator.id))
            mentor = mentor_res.scalar_one_or_none()

            student_res = await db.execute(select(Student).filter(Student.user_id == p.curator.id))
            student = student_res.scalar_one_or_none()

            if mentor:
                curator_name = mentor.full_name
            elif student:
                curator_name = student.full_name
            else:
                curator_name = p.curator.email

        result.append({
            "id": p.id,
            "curator": curator_name,
            "product": p.product.name if p.product else "—",
            "quantity": p.quantity,
            "total_price": p.total_price,
            "status": p.status,
            "comment": p.comment,
            "created_at": p.created_at,
        })

    return templates.TemplateResponse(
        name="wb_curator.html",
        context={
            "request": request,
            "purchases": result
        },
        request=request
    )