from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from jobpilot.config import ConfigError, load_profile
from jobpilot.dashboard import breakdown, queries
from jobpilot.dashboard.app import templates
from jobpilot.tailor import extract_keywords, keyword_coverage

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


def _coverage(application) -> dict | None:
    """The keyword coverage of the resume that actually shipped (§7).

    Read back from the application row rather than recomputed: recomputing would
    score today's resume_base.json, not the docx sitting on disk.
    """
    if application is None or not application["coverage_json"]:
        return None
    try:
        return json.loads(application["coverage_json"])
    except (json.JSONDecodeError, TypeError):
        return None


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
    coverage = _coverage(application)
    keywords = extract_keywords.load(conn, job_id)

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
            "coverage": coverage,
            "coverage_pct": round(coverage["score"] * 100) if coverage else None,
            # The band must reflect the decision the gate actually made, so the page
            # can never show "good" next to a job whose resume was refused.
            "required_pct": round(coverage.get("must_have_score", 0) * 100) if coverage else None,
            "coverage_band": keyword_coverage.gate_band(coverage) if coverage else None,
            "missed_all": keyword_coverage.all_missed(coverage) if coverage else [],
            "keywords": keywords,
            "tailor_prompt": tailor_prompt,
            "debug_prompt": debug_prompt,
        },
    )
