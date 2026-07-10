from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from jobpilot.config import ConfigError, load_profile
from jobpilot.dashboard import breakdown, queries
from jobpilot.dashboard.app import templates

router = APIRouter()


def _strength(conn, job) -> object | None:
    """Compute the §11.5 strength score if the resume is filled in; else None."""
    from jobpilot.tailor import resume_builder, strength_score
    from jobpilot.tailor.quality_check import check_placeholders

    try:
        resume = resume_builder.load_base()
        profile = load_profile()
    except (resume_builder.ResumeBuildError, ConfigError):
        return None
    if not check_placeholders(resume).ok:
        return None  # skeleton resume — a score would be meaningless

    reqs = queries.get_requirements(conn, job["id"])
    requirements = {
        "must_have": [dict(r) for r in reqs.get("must_have", [])],
        "nice_to_have": [dict(r) for r in reqs.get("nice_to_have", [])],
        "disqualifiers": [dict(r) for r in reqs.get("disqualifier", [])],
    }
    return strength_score.compute(resume, dict(job), requirements, profile)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: int):
    conn = request.state.db
    job = queries.get_job(conn, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")

    rows, notes = breakdown.parse(job["fit_reasoning"])
    application = conn.execute(
        "SELECT * FROM applications WHERE job_id = ?", (job_id,)
    ).fetchone()

    tailor_prompt = (
        f"Tailor my resume for job #{job_id} ({job['company']} {job['title']}). "
        f"Use the tailor module."
    )
    debug_prompt = (
        f"Explain why job #{job_id} ({job['company']} — {job['title']}) scored "
        f"{job['fit_score']}.\n\nFit breakdown:\n{job['fit_reasoning'] or '(none)'}\n\n"
        f"Job description:\n{(job['description'] or '(none captured)')[:2000]}"
    )

    return templates.TemplateResponse(
        request,
        "job_detail.html",
        {
            "active_page": "jobs",
            "today": date.today().strftime("%b %d, %Y"),
            "job": job,
            "breakdown": rows,
            "notes": notes,
            "requirements": queries.get_requirements(conn, job_id),
            "strength": _strength(conn, job),
            "application": application,
            "tailor_prompt": tailor_prompt,
            "debug_prompt": debug_prompt,
        },
    )
