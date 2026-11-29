from fastapi import APIRouter, Request
from fastapi.templating import Jinja2Templates
from app.auth import login_required

tools_router = APIRouter()


templates = Jinja2Templates(directory="app/templates")


@tools_router.get("/tools", name="tools.view") 
@login_required
async def view_tools(request: Request):
    return templates.TemplateResponse(
        name="tools.html",
        context={"request": request},
        request=request
    )
