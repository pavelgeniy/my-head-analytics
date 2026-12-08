"""Точка входа: uvicorn app.main:app"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.middleware.sessions import SessionMiddleware

from . import tracking, web
from .config import settings
from .db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    sched = None
    if settings.scheduler_enabled:
        from .scheduler import start_scheduler

        sched = start_scheduler()
    yield
    if sched:
        sched.shutdown(wait=False)


def create_app() -> FastAPI:
    app = FastAPI(title="My Head Analytics", lifespan=lifespan, docs_url="/api/docs", redoc_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        same_site="lax",
        https_only=settings.base_url.startswith("https://"),
        max_age=30 * 24 * 3600,
    )
    # Код отслеживания шлёт данные с сайта клиента — разрешаем кросс-доменные запросы (без cookie)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"])

    @app.exception_handler(web.LoginRequired)
    async def _login_required(request: Request, exc):
        return RedirectResponse("/login", status_code=303)

    @app.get("/health")
    def health():
        return {"ok": True}

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(tracking.router)
    app.include_router(web.router)
    return app


app = create_app()
