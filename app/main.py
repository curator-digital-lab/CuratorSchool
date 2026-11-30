import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from app.routes.directions import directions_router
from app.routes.students import students_router
from app.routes.export import export_router
from app.routes.teams import team_router
from app.routes.tools import tools_router
from app.routes.emails import emails_router
from app.routes.mentors import mentors_router
from app.routes.rating import rating_router
from app.routes.wb import wb_router
from app.routes.accounts import accounts_router
from app.routes.academy import academy_router
from app.routes.telegram import telegram_router
from app.services.mail import notification_worker
from app.services.telegram import telegram_polling_worker

from app.config import app_settings
from app.db import get_session
from app.models import User


class NoStoreMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        return response


@asynccontextmanager
async def lifespan(_app):
    tasks = []
    if app_settings.SMTP_HOST and app_settings.MAIL_FROM:
        tasks.append(asyncio.create_task(notification_worker()))
    if app_settings.TELEGRAM_TRANSPORT == "polling" and app_settings.telegram_available:
        tasks.append(asyncio.create_task(telegram_polling_worker()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(lifespan=lifespan)

# Сессии
app.add_middleware(
    SessionMiddleware,
    secret_key=app_settings.SECRET_KEY,
    same_site="lax",
    https_only=app_settings.SESSION_HTTPS_ONLY,
)

app.add_middleware(NoStoreMiddleware)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, exc):
    return JSONResponse(
        {"detail": [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]},
        status_code=422,
    )


# --- Auth routes ---
@app.get("/")
async def root():
    return RedirectResponse(url="/login")


@app.get("/healthz", include_in_schema=False)
async def health(db: AsyncSession = Depends(get_session)):
    try:
        await db.execute(select(User.session_version).limit(1))
    except (OSError, SQLAlchemyError):
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


# --- Routers ---
app.include_router(accounts_router)
app.include_router(telegram_router)
app.include_router(academy_router)
app.include_router(directions_router)
app.include_router(students_router)
app.include_router(export_router)
app.include_router(team_router)
app.include_router(tools_router)
app.include_router(emails_router)
app.include_router(mentors_router)
app.include_router(rating_router)
app.include_router(wb_router)
