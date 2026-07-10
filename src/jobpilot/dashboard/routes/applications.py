from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from jobpilot.dashboard.app import templates
from jobpilot.track import status as st

router = APIRouter()


@router.get("/applications", response_class=HTMLResponse)
def applications(request: Request):
    return templates.TemplateResponse(
        request,
        "applications.html",
        {
            "active_page": "applications",
            "today": date.today().strftime("%b %d, %Y"),
            "columns": st.KANBAN_COLUMNS,
            "board": st.board(request.state.db),
        },
    )


@router.post("/applications/{job_id}/status")
def move_card(request: Request, job_id: int, status: str = Form(...)):
    """Kanban drag-and-drop target. Rejects nonsensical transitions."""
    try:
        new_status = st.transition(request.state.db, job_id, status)
    except st.InvalidTransition as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"job_id": job_id, "status": new_status}
