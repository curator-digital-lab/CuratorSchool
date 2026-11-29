from fastapi import APIRouter, Request, Depends
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import joinedload
from app.db import get_session
from app.models import Student
from app.auth import login_required

emails_router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

@emails_router.get("/emails")
@login_required
async def view_emails_list(request: Request):
    return templates.TemplateResponse(name="email_list.html", context={"request": request},request=request)

@emails_router.get("/api/emails/all")
@login_required
async def get_all_students_data(request: Request, db: AsyncSession = Depends(get_session)):
    query = (
        select(Student)
        .options(joinedload(Student.user))
        .order_by(Student.institute, Student.full_name)
    )
    
    result = await db.execute(query)
    students = result.scalars().all()
    
    students_list = []
    for student in students:
        institute = student.institute if student.institute else "Без института"
        course = student.study_course if student.study_course else "?"
        group = student.study_group if student.study_group else "?"
        
        ikg = f"{institute} {course}-{group}"
        
        days = student.available_day
        if not days or days.lower() == 'none' or days == '':
            days_display = "Ещё не выбраны"
        else:
            days_display = days

        email = "Нет почты"
        if student.user and student.user.email:
            email = student.user.email

        students_list.append({
            "full_name": student.full_name,
            "institute": institute,
            "ikg": ikg,
            "tg_link": student.tg_link,
            "email": email,
            "days": days_display
        })
    
    return students_list
