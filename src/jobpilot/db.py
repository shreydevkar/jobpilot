"""SQLite connection, schema init, and job helpers."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from jobpilot.models import Job

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "jobs.db"
SCHEMA_PATH = PROJECT_ROOT / "data" / "schema.sql"


def db_path() -> Path:
    return Path(os.environ.get("JOBPILOT_DB", DEFAULT_DB_PATH))


def connect(path: Path | None = None, same_thread: bool = True) -> sqlite3.Connection:
    """Open a connection. `same_thread=False` is for the dashboard, where a
    request's connection is created on the event loop but used by the worker
    thread running the sync route handler — one thread at a time, never shared."""
    p = path or db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after the first release. CREATE TABLE IF NOT EXISTS won't add
# them to an existing jobs.db, so apply them explicitly.
_MIGRATIONS = (
    ("jobs", "deadline", "TEXT"),
    ("jobs", "dismissed", "INTEGER DEFAULT 0"),
    # Persisted so re-scoring never has to re-ask the model (see score/pipeline).
    ("jobs", "seniority_level", "TEXT"),
    ("jobs", "years_experience", "INTEGER"),
    ("jobs", "analyzed_at", "TEXT"),
    # Keyword coverage of the tailored resume (KEYWORD_TAILORING_SPEC §5-§7).
    # Stored rather than recomputed: the dashboard must show the coverage of the
    # docx that actually shipped, not of whatever resume_base.json says today.
    ("applications", "coverage_score", "REAL"),
    ("applications", "coverage_json", "TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, decl in _MIGRATIONS:
        existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    # Backfill analyzed_at for rows scored before the column existed. Without
    # this, the next re-score would pay to re-extract requirements it already has.
    conn.execute(
        "UPDATE jobs SET analyzed_at = ingested_at "
        "WHERE analyzed_at IS NULL AND description IS NOT NULL AND fit_score IS NOT NULL"
    )


def init(conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    conn = conn or connect()
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    _migrate(conn)
    conn.commit()
    return conn


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def upsert_job(conn: sqlite3.Connection, job: Job) -> bool:
    """Insert a job, or refresh mutable fields if (source, external_id) exists.

    Returns True if a new row was inserted. Scoring fields (sponsorship_status,
    track, fit_score, fit_reasoning) are never touched on update so re-ingest
    doesn't wipe Phase 2 work.
    """
    existing = conn.execute(
        "SELECT id FROM jobs WHERE source = ? AND external_id = ?",
        (job.source, job.external_id),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE jobs SET company = ?, title = ?, location = ?, remote = ?, url = ?,
                posted_at = COALESCE(?, posted_at),
                description = COALESCE(NULLIF(?, ''), description),
                sponsorship_status = COALESCE(sponsorship_status, ?)
            WHERE id = ?
            """,
            (
                job.company,
                job.title,
                job.location,
                int(job.remote),
                job.url,
                job.posted_at,
                job.description,
                job.sponsorship_status,
                existing["id"],
            ),
        )
        return False
    conn.execute(
        """
        INSERT INTO jobs (source, external_id, company, title, location, remote, url,
                          description, posted_at, ingested_at, sponsorship_status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            job.source,
            job.external_id,
            job.company,
            job.title,
            job.location,
            int(job.remote),
            job.url,
            job.description,
            job.posted_at,
            job.ingested_at or utcnow(),
            job.sponsorship_status,
        ),
    )
    return True
