from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from jobpilot.dashboard import queries
from jobpilot.dashboard.app import templates

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    conn = request.state.db
    filters = queries.JobFilters(limit=10, min_score=0, sort="fit")
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "active_page": "home",
            "today": date.today().strftime("%b %d, %Y"),
            "stats": queries.stats(conn),
            "top_jobs": queries.list_jobs(conn, filters),
            "active_apps": queries.active_applications(conn),
            "review_jobs": queries.needs_review(conn),
            "scheduler_on": getattr(request.app.state, "scheduler", None) is not None,
        },
    )
