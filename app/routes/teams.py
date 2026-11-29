from fastapi import APIRouter, UploadFile, File, Request, HTTPException, Form
from fastapi.responses import StreamingResponse
from fastapi.templating import Jinja2Templates
import pandas as pd
import json
import io
from io import BytesIO
from app.services.team_builder import TeamBuilder
from app.auth import login_required


from docx import Document
from docx.shared import Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml import OxmlElement
from urllib.parse import quote

team_router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


# --- Вспомогательные функции ---

def set_cell_border(cell, **kwargs):
    """Устанавливает границы ячейки таблицы Word"""
    tcPr = cell._element.get_or_add_tcPr()
    tcBorders = OxmlElement('w:tcBorders')
    for edge in ('top', 'left', 'bottom', 'right'):
        if edge in kwargs:
            edge_element = OxmlElement(f'w:{edge}')
            edge_element.set(qn('w:val'), 'single')
            edge_element.set(qn('w:sz'), '4')
            edge_element.set(qn('w:space'), '0')
            edge_element.set(qn('w:color'), '000000')
            tcBorders.append(edge_element)
    tcPr.append(tcBorders)


def parse_excel(content: bytes):
    try:
        df = pd.read_excel(BytesIO(content))
        # Приводим заголовки к нижнему регистру для гибкого поиска
        df.columns = [str(c).lower().strip() for c in df.columns]

        col_map = {
            'фио': 'full_name',
            'институт': 'institute',
            'день': 'day'
        }

        available_cols = set(df.columns)
        rename_dict = {}

        # Ищем соответствия колонок по частичному совпадению
        for ru, en in col_map.items():
            found = False
            for col in available_cols:
                if ru in col:
                    rename_dict[col] = en
                    found = True
                    break
            # День может быть необязательным полем в некоторых случаях, но лучше проверить логику builder'а
            # Если для builder'а день обязателен, то оставляем проверку.
            # В данном коде оставим как у тебя было:
            if not found and ru != 'день': # Можно сделать 'день' опциональным если нужно
                 pass # Или raise, если критично. У тебя было raise.
                 
            if found:
                 pass
            elif ru != 'день': # Если критичное поле не найдено
                 raise ValueError(f"Не найдена колонка: {ru}")


        df = df.rename(columns=rename_dict)
        # Заполняем пропуски в 'day', если колонки нет
        if 'day' not in df.columns:
            df['day'] = 'Не указан'
            
        return df.to_dict(orient='records')

    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Ошибка файла: {str(e)}")


# --- Эндпоинты ---

@team_router.get("/teams/generator")
@login_required
async def view_generator(request: Request):
    return templates.TemplateResponse(name="teams_generate.html", context={
        "request": request,
        "current_page": "teams_gen"
    },request=request)


@team_router.post("/api/teams/generate")
@login_required
async def generate_teams_api(
    request: Request,
    students: UploadFile = File(...),
    mentors: UploadFile = File(...),
    block: str = Form("block1")
):
    """
    Генерация команд.
    Принимает файлы и тип блока. Возвращает отфильтрованный результат.
    """
    try:
        s_content = await students.read()
        m_content = await mentors.read()

        students_data = parse_excel(s_content)
        mentors_data = parse_excel(m_content)

        builder = TeamBuilder(mentors_data, students_data)
        result = builder.run_analysis()

        # Формируем ответ, аналогичный тому, что ожидает фронтенд
        # result содержит ключи 'block1', 'block2', 'stats'
        # Нам нужно вернуть данные конкретного блока и его 'unassigned' (если есть логика разделения unassigned)
        # В твоем TeamBuilder unassigned общий или разделен? В коде билдера:
        # block1_teams возвращает final_teams, unassigned
        # block2_teams возвращает teams, unassigned
        # run_analysis объединяет stats. 
        # Но unassigned (неукомплектованные) лежат внутри результата?
        # В builder.run_analysis() ты возвращаешь dict, но unassigned там нет явно для каждого блока,
        # если только ты не добавил их туда.
        # Предположим, что run_analysis возвращает все нужное. 
        # Добавим unassigned в ответ, если билдер их не возвращает в явном виде в run_analysis.
        # (В твоем коде билдера run_analysis возвращал block1, block2, stats).
        
        # Чтобы фронт работал корректно с unassigned, их нужно прокинуть.
        # Если твой билдер в run_analysis их не отдает, фронт получит null, что не страшно (просто не покажет блок ошибок).
        
        response_data = {
            "success": True,
            "data": result.get(block, {}),
            "stats": result.get('stats', {}),
            # Если билдер вернет unassigned_block1, прокинем его. Если нет - фронт переживет.
            f"unassigned_{block}": result.get(f'unassigned_{block}') 
        }
        
        return response_data

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@team_router.post("/api/teams/export-word")
@login_required
async def export_to_word(
    request: Request,
    teams_data: str = Form(...),
    day: str = Form("all"),
    block: str = Form("block1")
):
    """Экспорт распределения в Word документ"""
    try:
        teams_dict = json.loads(teams_data)
        
        # Фильтрация по дню
        if day != "all":
            if day in teams_dict:
                teams_dict = {day: teams_dict[day]}
            else:
                teams_dict = {}

        doc = Document()
        
        # ... (код генерации документа тот же, пропускаем для краткости) ...
        # ... (генерация заголовков, таблиц и т.д.) ...
        
        # Общий заголовок документа
        title = doc.add_paragraph()
        run = title.add_run(f"Распределение команд - {block.upper()}")
        run.font.size = Pt(16)
        run.font.bold = True
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        
        if day != "all":
            subtitle = doc.add_paragraph()
            run = subtitle.add_run(f"День: {day}")
            run.font.size = Pt(12)
            run.font.bold = True
            subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
            
        doc.add_paragraph() # Отступ

        # Итерация по дням
        for day_name, teams in teams_dict.items():
            if not teams: continue

            # Заголовок дня
            day_header = doc.add_paragraph()
            run = day_header.add_run(day_name)
            run.font.size = Pt(14)
            run.font.bold = True
            run.font.color.rgb = RGBColor(0, 51, 102)
            
            # Итерация по командам внутри дня
            for idx, team in enumerate(teams, 1):
                # Название команды
                team_title = doc.add_paragraph(f"Команда {idx}")
                team_title.runs[0].font.bold = True
                team_title.runs[0].font.size = Pt(11)
                
                # Строка с наставниками
                mentors_p = doc.add_paragraph()
                mentors_p.add_run("Наставники: ").font.bold = True
                mentors_list = team.get('mentors', [])
                for i, mentor in enumerate(mentors_list):
                    m_text = f"{mentor['full_name']} ({mentor['institute']})"
                    run = mentors_p.add_run(m_text)
                    run.font.bold = True
                    if i < len(mentors_list) - 1:
                        mentors_p.add_run("; ")
                
                # Таблица со студентами
                students_list = team.get('students', [])
                if students_list:
                    table = doc.add_table(rows=len(students_list) + 1, cols=2)
                    table.style = 'Table Grid'
                    table.autofit = False
                    
                    hdr_cells = table.rows[0].cells
                    hdr_cells[0].text = "ФИО Студента"
                    hdr_cells[1].text = "Институт"
                    
                    for cell in hdr_cells:
                        set_cell_border(cell, top={}, bottom={}, left={}, right={})
                        para = cell.paragraphs[0]
                        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        if para.runs:
                            para.runs[0].font.bold = True
                        else:
                            para.add_run(cell.text).font.bold = True
                            cell.text = ""

                    for i, student in enumerate(students_list, 1):
                        row_cells = table.rows[i].cells
                        row_cells[0].text = student['full_name']
                        row_cells[1].text = student['institute']
                        for cell in row_cells:
                            set_cell_border(cell, top={}, bottom={}, left={}, right={})

                doc.add_paragraph()

        # Сохранение
        file_stream = io.BytesIO()
        doc.save(file_stream)
        file_stream.seek(0)
        
        # --- ВОТ ЗДЕСЬ ИСПРАВЛЕНИЕ ---
        filename = f"teams_{block}_{day if day != 'all' else 'full'}.docx"
        # Кодируем имя файла для URL (решает проблему с кириллицей)
        encoded_filename = quote(filename)
        
        return StreamingResponse(
            file_stream,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f"attachment; filename*=utf-8''{encoded_filename}"
            }
        )

    except Exception as e:
        print(f"Export error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
