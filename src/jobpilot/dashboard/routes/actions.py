"""POST endpoints behind the dashboard's action buttons (PLAN.md §14.1).

Long work is handed to the background queue and reported over SSE; each handler
returns an HTMX fragment immediately.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from jobpilot import db
from jobpilot.dashboard.app import templates
from jobpilot.dashboard.background import Task

router = APIRouter(prefix="/actions")

VALID_SPONSORSHIP = {"sponsors", "no_sponsorship", "unknown"}


def _toast(request: Request, message: str, tone: str = "info") -> HTMLResponse:
    return templates.TemplateResponse(request, "partials/toast.html",
                                      {"message": message, "tone": tone})


@router.post("/refresh", response_class=HTMLResponse)
def refresh(request: Request):
    """Ingest every enabled source, then score whatever is new."""
    queue = request.app.state.queue

    def work(task: Task) -> dict:
        from jobpilot.config import load_sources
        from jobpilot.ingest import get_ingesters
        from jobpilot.score import pipeline as score_pipeline

        worker_conn = db.connect(request.app.state.db_path, same_thread=False)
        try:
            new_jobs = 0
            for name, ingester in get_ingesters(load_sources()).items():
                queue.progress(task, f"ingesting {name}")
                try:
                    result = ingester.ingest(worker_conn)
                    new_jobs += result.new
                finally:
                    ingester.close()
            queue.progress(task, f"{new_jobs} new jobs — scoring")
            stats = score_pipeline.run(worker_conn, limit=200, fetch_jds=False)
            return {"new_jobs": new_jobs, "scored": stats.scored, "excluded": stats.excluded}
        finally:
            worker_conn.close()

    queue.submit("refresh", 0, work)
    return _toast(request, "Refreshing — ingesting sources, then scoring new jobs.")


@router.post("/tailor/{job_id}", response_class=HTMLResponse)
def tailor(request: Request, job_id: int):
    conn = request.state.db
    if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
        raise HTTPException(404, "job not found")

    queue = request.app.state.queue

    def work(task: Task) -> dict:
        from jobpilot.tailor import pipeline

        # A worker thread needs its own connection.
        worker_conn = db.connect(request.app.state.db_path, same_thread=False)
        try:
            result = pipeline.run(
                worker_conn, job_id,
                on_progress=lambda msg: queue.progress(task, msg),
            )
            from jobpilot.tailor import keyword_coverage

            coverage = result.coverage or {}
            return {
                "resume_path": str(result.resume_path) if result.resume_path else None,
                "strength": result.strength.score,
                "capped": result.strength.capped_by_knockout,
                "gaps": result.strength.gaps[:3],
                "rejected": result.bullets_rejected,
                "status": result.status,
                "coverage": round(coverage.get("score", 0) * 100),
                "missed": keyword_coverage.all_missed(coverage)[:6] if coverage else [],
                "missing_must_haves": len(coverage.get("missed", {}).get("must_have", [])) if coverage else 0,
                "total_must_haves": (len(coverage.get("missed", {}).get("must_have", []))
                                     + len(coverage.get("matched", {}).get("must_have", []))) if coverage else 0,
            }
        finally:
            worker_conn.close()

    queue.submit("tailor", job_id, work)
    return _toast(request, "Tailoring started — you'll get a toast when the resume is ready.")


@router.post("/autopilot", response_class=HTMLResponse)
def autopilot(request: Request, top: int = Form(5), min_score: float = Form(70.0)):
    """Tailor the top N unapplied jobs so a resume is waiting when you open them.

    Prefill is NOT automated: the headed browser is the human-review step (§19).
    """
    top = max(1, min(top, 25))  # a runaway N would burn the subscription window
    queue = request.app.state.queue

    def work(task: Task) -> dict:
        from jobpilot.llm import QuotaExhausted
        from jobpilot.llm.claude_cli import ClaudeCLI
        from jobpilot.tailor import pipeline
        from jobpilot.tailor.resume_builder import ResumeBuildError

        worker_conn = db.connect(request.app.state.db_path, same_thread=False)
        try:
            rows = worker_conn.execute(
                """SELECT j.id, j.company, j.title
                     FROM jobs j
                LEFT JOIN applications a ON a.job_id = j.id
                    WHERE a.id IS NULL AND j.fit_score >= ?
                      AND j.sponsorship_status IN ('sponsors', 'unknown')
                 ORDER BY j.fit_score DESC LIMIT ?""",
                (min_score, top),
            ).fetchall()
            if not rows:
                return {"tailored": 0, "message": "nothing above that score is unapplied"}

            # ONE client across all jobs, or each gets a fresh rate-limit window.
            client = ClaudeCLI(conn=worker_conn)
            done, failed = [], []
            for i, row in enumerate(rows, 1):
                queue.progress(task, f"[{i}/{len(rows)}] tailoring {row['company']} — {row['title'][:40]}")
                try:
                    pipeline.run(worker_conn, row["id"], cli=client)
                except QuotaExhausted:
                    queue.progress(task, f"quota hit — stopped after {len(done)}; re-run later")
                    break
                except ResumeBuildError:
                    failed.append(row["id"])
                    continue
                done.append(row["id"])
            return {"tailored": len(done), "failed": len(failed), "calls": client.calls_made}
        finally:
            worker_conn.close()

    queue.submit("autopilot", 0, work)
    return _toast(request, f"Autopilot started — tailoring up to {top} jobs. "
                           "Resumes appear on each job page as they finish.")


@router.post("/screen/{job_id}", response_class=HTMLResponse)
def screen(request: Request, job_id: int):
    """Opt-in AI-recruiter simulation (§11.5). One claude CLI call."""
    conn = request.state.db
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise HTTPException(404, "job not found")

    queue = request.app.state.queue

    def work(task: Task) -> dict:
        from jobpilot.llm import ClaudeCLI
        from jobpilot.tailor import resume_builder, strength_score

        worker_conn = db.connect(request.app.state.db_path, same_thread=False)
        try:
            queue.progress(task, "running 30-second recruiter screen")
            resume = resume_builder.load_base()
            return strength_score.simulate_screen(resume, dict(job), ClaudeCLI(conn=worker_conn))
        finally:
            worker_conn.close()

    queue.submit("screen", job_id, work)
    return _toast(request, "Running AI screener simulation…")


@router.post("/prefill/{job_id}", response_class=HTMLResponse)
def prefill(request: Request, job_id: int):
    """Open a real, visible browser with the form filled in. Never submits.

    Preconditions are validated synchronously so the user gets an immediate,
    useful error instead of a browser that flashes open and dies.
    """
    from jobpilot.apply import pipeline as apply_pipeline

    conn = request.state.db
    try:
        apply_pipeline.prepare(conn, job_id)
    except apply_pipeline.ApplyError as exc:
        return _toast(request, str(exc), tone="error")

    queue = request.app.state.queue

    def work(task: Task) -> dict:
        from jobpilot.apply.session import browser_page
        from jobpilot.config import load_profile
        from jobpilot.llm import ClaudeCLI

        worker_conn = db.connect(request.app.state.db_path, same_thread=False)
        try:
            ctx = apply_pipeline.prepare(worker_conn, job_id)
            queue.progress(task, f"opening {ctx.ats} form")
            with browser_page() as page:
                # Without a cli the open-ended questions are left blank.
                report = apply_pipeline.prefill_page(
                    page, ctx, load_profile(),
                    cli=ClaudeCLI(conn=worker_conn),
                    on_progress=lambda msg: queue.progress(task, msg),
                )
                apply_pipeline.mark_prefilled(worker_conn, job_id)
                if report.unverified:
                    queue.progress(task, f"⚠ {len(report.unverified)} answer(s) contain "
                                         f"unverified claims — marked in the form text")
                queue.progress(task, "form prefilled — review it, submit yourself, then click 'Mark applied'")
                # Hold the browser open until the human closes it.
                page.wait_for_event("close", timeout=30 * 60 * 1000)
            return {
                "filled": report.filled + report.uploaded,
                "skipped": report.skipped,
                "answered": report.answered,
                "unverified": report.unverified,
                "answers_path": str(report.answers_path) if report.answers_path else None,
            }
        finally:
            worker_conn.close()

    queue.submit("prefill", job_id, work)
    return _toast(request, "Opening a browser with the form prefilled — JobPilot will not submit it.")


@router.post("/sponsorship/{job_id}", response_class=HTMLResponse)
def set_sponsorship(request: Request, job_id: int, status: str = Form(...)):
    """Manual classification from the Home page's 'Needs review' section."""
    if status not in VALID_SPONSORSHIP:
        raise HTTPException(400, "invalid status")
    conn = request.state.db
    conn.execute("UPDATE jobs SET sponsorship_status = ? WHERE id = ?", (status, job_id))
    conn.commit()
    return _toast(request, f"Marked as {status.replace('_', ' ')}.", tone="success")


@router.post("/dismiss/{job_id}", response_class=HTMLResponse)
def dismiss(request: Request, job_id: int):
    conn = request.state.db
    conn.execute("UPDATE jobs SET dismissed = 1 WHERE id = ?", (job_id,))
    conn.commit()
    return _toast(request, "Dismissed.", tone="success")


@router.post("/mark_applied/{job_id}", response_class=HTMLResponse)
def mark_applied(request: Request, job_id: int):
    """For applications submitted through another channel (e.g. a referral email)."""
    conn = request.state.db
    now = db.utcnow()
    existing = conn.execute("SELECT id FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    if existing:
        conn.execute("UPDATE applications SET status='submitted', submitted_at=?, last_updated=? WHERE id=?",
                     (now, now, existing["id"]))
    else:
        conn.execute("INSERT INTO applications (job_id, status, submitted_at, last_updated) "
                     "VALUES (?, 'submitted', ?, ?)", (job_id, now, now))
    conn.commit()
    return _toast(request, "Marked as applied.", tone="success")


@router.get("/download/{job_id}")
def download_resume(request: Request, job_id: int):
    conn = request.state.db
    row = conn.execute("SELECT resume_path FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    if row is None or not row["resume_path"]:
        raise HTTPException(404, "no tailored resume yet")
    path = Path(row["resume_path"])
    if not path.exists():
        raise HTTPException(404, "resume file missing from disk")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )
