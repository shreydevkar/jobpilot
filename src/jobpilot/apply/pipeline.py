"""Phase 5 orchestration (PLAN.md §12).

The one thing this module must never do is submit an application. It prefills,
then hands control to the human and waits for them to confirm they submitted.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from jobpilot import db
from jobpilot.apply import ats_detector
from jobpilot.apply.form_fillers import FillReport, get_filler

TAILORED_STATUSES = ("tailored", "prefilled", "submitted", "oa", "phone", "onsite", "offer")


class ApplyError(RuntimeError):
    pass


@dataclass
class PrefillContext:
    job: dict
    resume_path: Path
    cover_letter: str | None
    ats: str


def prepare(conn: sqlite3.Connection, job_id: int) -> PrefillContext:
    """Validate preconditions before we open a browser."""
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ApplyError(f"no job with id {job_id}")
    job = dict(row)

    ats = ats_detector.detect(job["url"])
    if ats not in ats_detector.SUPPORTED:
        raise ApplyError(
            f"unsupported ATS for {job['url']} (detected: {ats}). "
            "Apply manually, then use `jobpilot` to mark it applied."
        )

    app_row = conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    if app_row is None or app_row["status"] not in TAILORED_STATUSES:
        raise ApplyError(f"job {job_id} has no tailored resume yet — run `jobpilot tailor {job_id}` first")

    resume_path = Path(app_row["resume_path"] or "")
    if not resume_path.exists():
        raise ApplyError(f"tailored resume missing from disk: {resume_path}")

    cover_letter = None
    cl_path = app_row["cover_letter_path"]
    if cl_path and Path(cl_path).exists():
        cover_letter = Path(cl_path).read_text(encoding="utf-8")

    return PrefillContext(job=job, resume_path=resume_path, cover_letter=cover_letter, ats=ats)


def prefill_page(page, ctx: PrefillContext, profile: dict) -> FillReport:
    """Navigate and fill. Never clicks anything that could submit."""
    filler = get_filler(ctx.job["url"])
    if filler is None:
        raise ApplyError(f"no form filler for {ctx.ats}")

    page.goto(ctx.job["url"], wait_until="domcontentloaded")
    page.wait_for_timeout(1500)  # let React-rendered forms mount
    return filler.fill(page, profile, ctx.resume_path, ctx.cover_letter)


def mark_prefilled(conn: sqlite3.Connection, job_id: int) -> None:
    conn.execute(
        "UPDATE applications SET status = 'prefilled', last_updated = ? "
        "WHERE job_id = ? AND status = 'tailored'",
        (db.utcnow(), job_id),
    )
    conn.commit()


def mark_submitted(conn: sqlite3.Connection, job_id: int) -> None:
    """Called ONLY after the human confirms they clicked submit themselves."""
    now = db.utcnow()
    conn.execute(
        "UPDATE applications SET status = 'submitted', submitted_at = ?, last_updated = ? WHERE job_id = ?",
        (now, now, job_id),
    )
    conn.commit()
