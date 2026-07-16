"""Phase 4 orchestration: JSON resume -> keyword profile -> tailored bullets ->
one-page trim -> quality gate -> coverage gate -> docx + cover letter + strength
score, recorded as an `applications` row."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from jobpilot import db
from jobpilot.config import load_profile
from jobpilot.llm import ClaudeCLI
from jobpilot.tailor import (
    bullet_rewriter,
    cover_letter,
    extract_keywords,
    keyword_coverage,
    quality_check,
    resume_builder,
    strength_score,
)
from jobpilot.track import status as st


@dataclass
class TailorResult:
    job_id: int
    resume_path: Path | None
    cover_letter_path: Path | None
    strength: strength_score.StrengthResult
    bullets_rewritten: int
    bullets_rejected: int
    rejections: list[str]
    coverage: dict = field(default_factory=dict)
    status: str = st.TAILORED
    bullets_dropped: list[str] = field(default_factory=list)
    missing_keywords: list[str] = field(default_factory=list)

    @property
    def written(self) -> bool:
        """False when the coverage gate refused to produce a resume (§6)."""
        return self.resume_path is not None


def _requirements(conn: sqlite3.Connection, job_id: int) -> dict:
    rows = conn.execute("SELECT kind, text, category FROM requirements WHERE job_id = ?", (job_id,)).fetchall()
    grouped: dict[str, list] = {"must_have": [], "nice_to_have": [], "disqualifiers": []}
    for r in rows:
        key = "disqualifiers" if r["kind"] == "disqualifier" else r["kind"]
        grouped.setdefault(key, []).append({"text": r["text"], "category": r["category"]})
    return grouped


# Statuses that mean the application has moved past tailoring; re-tailoring must
# never drag one of them backwards.
_PROTECTED = ("submitted", "oa", "phone", "onsite", "offer", "rejected")


def _upsert_application(conn: sqlite3.Connection, job_id: int, resume_path: Path | None,
                        cl_path: Path | None, new_status: str, coverage: dict) -> str:
    existing = conn.execute(
        "SELECT id, status, resume_path, cover_letter_path FROM applications WHERE job_id = ?", (job_id,)
    ).fetchone()
    now = db.utcnow()
    cov_score = coverage.get("score")
    cov_json = json.dumps(coverage) if coverage else None

    if existing:
        if existing["status"] in _PROTECTED:
            # Already sent. Record the fresh coverage read, but the status is history.
            conn.execute(
                "UPDATE applications SET coverage_score = ?, coverage_json = ?, last_updated = ? WHERE id = ?",
                (cov_score, cov_json, now, existing["id"]),
            )
            conn.commit()
            return existing["status"]
        # A refused (poor-coverage) re-tailor must not delete the docx a previous,
        # better run produced — keep the old paths rather than nulling them out.
        resume = str(resume_path) if resume_path else existing["resume_path"]
        cover = str(cl_path) if cl_path else existing["cover_letter_path"]
        conn.execute(
            "UPDATE applications SET status = ?, resume_path = ?, cover_letter_path = ?, "
            "coverage_score = ?, coverage_json = ?, last_updated = ? WHERE id = ?",
            (new_status, resume, cover, cov_score, cov_json, now, existing["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO applications (job_id, status, resume_path, cover_letter_path, "
            "coverage_score, coverage_json, last_updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (job_id, new_status, str(resume_path) if resume_path else None,
             str(cl_path) if cl_path else None, cov_score, cov_json, now),
        )
    conn.commit()
    return new_status


def _status_for(coverage: dict) -> str:
    return {
        "good": st.TAILORED,
        "low": st.TAILORED_LOW_COVERAGE,
        "poor": st.POOR_FIT_KEYWORD,
    }[keyword_coverage.gate_band(coverage)]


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
        on_progress("extracting JD keywords")
    keywords = extract_keywords.get_or_extract(conn, job, cli)

    if on_progress:
        on_progress("rewriting bullets")
    tailored, results, ranks = bullet_rewriter.tailor_resume(base, job, requirements, cli,
                                                             keywords=keywords)

    # §4: order the skills the JD asked for first — but never add one. Anything
    # the JD wants that the base resume doesn't have is logged, not invented.
    tailored["skills"] = resume_builder.reorder_skills(tailored.get("skills") or {}, keywords)
    missing = resume_builder.missing_skill_keywords(base, keywords)
    resume_builder.log_missing_keywords(job, missing)

    # §2.5: one page. Drops the lowest-keyword-scoring bullets, never an entry's lead.
    tailored, dropped = resume_builder.fit_to_one_page(tailored, ranks)

    coverage = keyword_coverage.coverage_score(resume_builder.to_text(tailored), keywords)
    new_status = _status_for(coverage)

    if on_progress:
        on_progress("scoring application strength")
    strength = strength_score.compute(tailored, job, requirements, profile)

    def result(path: Path | None, cl: Path | None, status: str) -> TailorResult:
        return TailorResult(
            job_id=job_id,
            resume_path=path,
            cover_letter_path=cl,
            strength=strength,
            bullets_rewritten=sum(1 for r in results if r.rewritten),
            bullets_rejected=sum(1 for r in results if not r.rewritten),
            rejections=[f"{r.bullet_id}: {'; '.join(r.reasons)}" for r in results if r.reasons],
            coverage=coverage,
            status=status,
            bullets_dropped=dropped,
            missing_keywords=missing,
        )

    if dry_run:
        return result(Path("(dry-run)"), None, new_status)

    # §6: below 50% coverage no file is written. Tailoring harder cannot fix a
    # resume that is missing most of what the JD requires — and the only way to
    # "fix" it here would be to write something untrue.
    if new_status == st.POOR_FIT_KEYWORD:
        _upsert_application(conn, job_id, None, None, new_status, coverage)
        return result(None, None, new_status)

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

    final_status = _upsert_application(conn, job_id, out, cl_path, new_status, coverage)
    return result(out, cl_path, final_status)
