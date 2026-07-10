"""FastAPI app factory (PLAN.md §14).

Single user, no auth, never exposed to the network: bind 127.0.0.1 and reject
any request whose Host header isn't localhost (§14.6).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from jobpilot import db

BASE_DIR = Path(__file__).parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "testserver"}

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _fmt_score(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}"


templates.env.filters["score"] = _fmt_score


def get_conn() -> sqlite3.Connection:
    return db.connect()


def create_app(db_path: Path | None = None) -> FastAPI:
    from jobpilot.dashboard.background import EventBus, TaskQueue

    app = FastAPI(title="JobPilot", docs_url=None, redoc_url=None)
    app.state.db_path = db_path
    app.state.bus = EventBus()
    app.state.queue = TaskQueue(app.state.bus)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.on_event("shutdown")
    def _shutdown() -> None:
        app.state.queue.shutdown()

    @app.middleware("http")
    async def localhost_only(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in ALLOWED_HOSTS:
            return PlainTextResponse("JobPilot is local-only.", status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def attach_db(request: Request, call_next):
        conn = db.connect(app.state.db_path, same_thread=False)
        request.state.db = conn
        try:
            return await call_next(request)
        finally:
            conn.close()

    from jobpilot.dashboard.routes import (
        actions,
        applications,
        events,
        home,
        job_detail,
        jobs,
        settings,
    )

    app.include_router(home.router)
    app.include_router(jobs.router)
    app.include_router(job_detail.router)
    app.include_router(applications.router)
    app.include_router(settings.router)
    app.include_router(actions.router)
    app.include_router(events.router)
    return app
