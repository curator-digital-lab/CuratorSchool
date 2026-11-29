from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select, asc
from sqlalchemy.orm import selectinload
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession
from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from openpyxl.styles import Alignment
import io

from app.auth import login_required, require_staff
from app.db import get_session
from app.models import Student, StudentBlockScore, StudentGroup, Group, MentorGroup
from app.services.academy import TRAINING_BLOCKS

export_router = APIRouter(
    prefix="/export",
    tags=["Export"]
)

templates = Jinja2Templates(directory="app/templates")

INSTITUTE_MAP = {
    "ИПГС": "IPGS",
    "ИГЭС": "IGES",
    "ИЦТМС": "ICTMS",
    "ИАГ": "IAG",
    "ИЭУКСН": "IEUKSN",
    "ИИЭСМ": "IIESM",
    "МФ": "MF"
}

@export_router.get("/", name="students_export.form")
@login_required
async def export_form(request: Request):
    institutes = list(INSTITUTE_MAP.keys())
    return templates.TemplateResponse(
        name="students_export.html",
        context={"request": request, "institutes": institutes},
        request=request
    )

@export_router.get("/download", name="students_export.download", dependencies=[Depends(require_staff)])
async def export_students(
    session: AsyncSession = Depends(get_session),
    institute: str | None = Query(None)
):
    # Подзапрос студентов, которые отказались
    subquery_dropout = (
        select(StudentBlockScore.student_id)
        .where(StudentBlockScore.dropout == True)
        .distinct()
    )

    query = select(Student).options(
        selectinload(Student.block_scores),
        selectinload(Student.student_groups)
            .selectinload(StudentGroup.group)
            .selectinload(Group.mentor_groups)
            .selectinload(MentorGroup.mentor)
    ).where(
        ~Student.user_id.in_(subquery_dropout)
    )

    if institute:
        query = query.where(Student.institute == institute)

    query = query.order_by(
        asc(Student.institute),
        asc(Student.study_course),
        asc(Student.study_group),
        asc(Student.full_name)
    )

    students = (await session.scalars(query)).all()

    workbook = Workbook()

    block_headers = [
        "ФИО", "Институт", "Курс", "Группа", "VK", "Telegram",
        "1 занятие", "2 занятие", "3 занятие", "Характеристика",
        "Наставник 1", "Институт наставника 1", "VK наставника 1", "TG наставника 1",
        "Наставник 2", "Институт наставника 2", "VK наставника 2", "TG наставника 2",
    ]

    blocks = {block_id: [] for block_id in TRAINING_BLOCKS}
    unassigned = []
    for student in students:
        assignments = {}
        for assignment in sorted(student.student_groups, key=lambda item: item.id):
            assignments[assignment.block_id] = assignment
        scores = {score.block_id: score for score in student.block_scores}
        included = False
        for block_id in TRAINING_BLOCKS:
            assignment = assignments.get(block_id)
            group = assignment.group if assignment else None
            score = scores.get(block_id)
            if group and group.block_id != block_id:
                group = None
            if group is None and score is None:
                continue
            mentors = sorted(
                (link.mentor for link in group.mentor_groups if link.mentor),
                key=lambda mentor: mentor.full_name,
            ) if group else []
            blocks[block_id].append((student, score, mentors))
            included = True
        if not included:
            unassigned.append((student, None, []))

    sheets = [(f"{block_id} блок", rows) for block_id, rows in blocks.items()]
    sheets.append(("Без распределения", unassigned))
    for index, (sheet_title, rows) in enumerate(sheets):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        sheet.title = sheet_title
        sheet.append(block_headers)

        rows.sort(key=lambda row: ", ".join(mentor.full_name for mentor in row[2]))
        for s, bs, mentors in rows:
            m1 = mentors[0] if len(mentors) > 0 else None
            m2 = mentors[1] if len(mentors) > 1 else None
            row = [
                s.full_name,
                s.institute or "",
                s.study_course or "",
                s.study_group or "",
                s.vk_link or "",
                s.tg_link or "",
                bs.day1 if bs else None,
                bs.day2 if bs else None,
                bs.day3 if bs else None,
                bs.characteristic if bs else None,
                m1.full_name if m1 else "",
                m1.institute or "" if m1 else "",
                m1.vk_link or "" if m1 else "",
                m1.tg_link or "" if m1 else "",
                m2.full_name if m2 else "",
                m2.institute or "" if m2 else "",
                m2.vk_link or "" if m2 else "",
                m2.tg_link or "" if m2 else "",
            ]
            sheet.append(row)
            for cell in sheet[sheet.max_row]:
                if cell.data_type == "f":
                    cell.data_type = "s"

        char_col_idx = block_headers.index("Характеристика") + 1
        char_col_letter = get_column_letter(char_col_idx)
        for cell in sheet[char_col_letter]:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.column_dimensions[char_col_letter].width = 60

        for col in range(1, len(block_headers)):
            max_length = 0
            column_letter = get_column_letter(col)
            for cell in sheet[column_letter]:
                if cell.value:
                    max_length = max(max_length, len(str(cell.value)))
            sheet.column_dimensions[column_letter].width = min(max_length + 2, 50)

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)

    eng_institute = INSTITUTE_MAP.get(institute, "") if institute else ""
    filename = f"students_{eng_institute}.xlsx" if eng_institute else "students.xlsx"

    headers = {"Content-Disposition": f"attachment; filename={filename}"}

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=headers
    )
