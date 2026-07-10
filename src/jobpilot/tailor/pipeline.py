"""Phase 4 orchestration: JSON resume -> tailored bullets -> quality gate ->
docx + cover letter + strength score, recorded as an `applications` row."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from jobpilot import db
from jobpilot.config import load_profile
from jobpilot.llm import ClaudeCLI
from jobpilot.tailor import bullet_rewriter, cover_letter, quality_check, resume_builder, strength_score


@dataclass
class TailorResult:
    job_id: int
    resume_path: Path
    cover_letter_path: Path | None
    strength: strength_score.StrengthResult
    bullets_rewritten: int
    bullets_rejected: int
    rejections: list[str]


def _requirements(conn: sqlite3.Connection, job_id: int) -> dict:
    rows = conn.execute("SELECT kind, text, category FROM requirements WHERE job_id = ?", (job_id,)).fetchall()
    grouped: dict[str, list] = {"must_have": [], "nice_to_have": [], "disqualifiers": []}
    for r in rows:
        key = "disqualifiers" if r["kind"] == "disqualifier" else r["kind"]
        grouped.setdefault(key, []).append({"text": r["text"], "category": r["category"]})
    return grouped


def _upsert_application(conn: sqlite3.Connection, job_id: int, resume_path: Path, cl_path: Path | None) -> None:
    existing = conn.execute(
        "SELECT id, status FROM applications WHERE job_id = ?", (job_id,)
    ).fetchone()
    now = db.utcnow()
    if existing:
        # Don't regress a submitted application back to 'tailored'.
        status = existing["status"] if existing["status"] in ("submitted", "oa", "phone", "onsite", "offer") else "tailored"
        conn.execute(
            "UPDATE applications SET status = ?, resume_path = ?, cover_letter_path = ?, last_updated = ? WHERE id = ?",
            (status, str(resume_path), str(cl_path) if cl_path else None, now, existing["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO applications (job_id, status, resume_path, cover_letter_path, last_updated) "
            "VALUES (?, 'tailored', ?, ?, ?)",
            (job_id, str(resume_path), str(cl_path) if cl_path else None, now),
        )
    conn.commit()


def run(
    conn: sqlite3.Connection,
    job_id: int,
    cli: ClaudeCLI | None = None,
    write_cover_letter: bool = True,
    dry_run: bool = False,
    resume_path: Path | None = None,
    out_dir: Path | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> TailorResult:
    cli = cli or ClaudeCLI(conn=conn)
    job = dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())
    profile = load_profile()
    base = resume_builder.load_base(resume_path)
    requirements = _requirements(conn, job_id)

    # Check placeholders BEFORE any CLI call: rewriting "TODO: fill this in"
    # would waste the user's subscription quota to produce nothing usable.
    check = quality_check.check_placeholders(base)
    if not check.ok:
        raise resume_builder.ResumeBuildError(
            "resume_base.json still has placeholders — fill them in first:\n  "
            + "\n  ".join(check.reasons)
        )

    if on_progress:
        on_progress("rewriting bullets")
    tailored, results = bullet_rewriter.tailor_resume(base, job, requirements, cli)

    if on_progress:
        on_progress("scoring application strength")
    strength = strength_score.compute(tailored, job, requirements, profile)

    if dry_run:
        return TailorResult(job_id, Path("(dry-run)"), None, strength,
                            sum(1 for r in results if r.rewritten),
                            sum(1 for r in results if not r.rewritten),
                            [f"{r.bullet_id}: {'; '.join(r.reasons)}" for r in results if r.reasons])

    if on_progress:
        on_progress("building docx")
    out = resume_builder.build(
        tailored, job,
        out_path=(out_dir / resume_builder.output_path(job).name) if out_dir else None,
    )

    cl_path = None
    if write_cover_letter:
        if on_progress:
            on_progress("writing cover letter")
        try:
            text = cover_letter.generate(tailored, job, profile, cli)
            cl_path = cover_letter.save(text, job, base_dir=out_dir)
        except cover_letter.CoverLetterError:
            cl_path = None  # a bad cover letter is skipped, never shipped

    _upsert_application(conn, job_id, out, cl_path)

    return TailorResult(
        job_id=job_id,
        resume_path=out,
        cover_letter_path=cl_path,
        strength=strength,
        bullets_rewritten=sum(1 for r in results if r.rewritten),
        bullets_rejected=sum(1 for r in results if not r.rewritten),
        rejections=[f"{r.bullet_id}: {'; '.join(r.reasons)}" for r in results if r.reasons],
    )
