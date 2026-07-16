"""Application state machine (PLAN.md §7 statuses, §14.1 kanban).

Transitions are validated so a drag-and-drop mistake can't put an application
into a nonsensical state (e.g. 'offer' on something never submitted).
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from jobpilot import db

QUEUED = "queued"
TAILORED = "tailored"
# Tailored, but the resume covers only 50-70% of the JD's keyword surface
# (KEYWORD_TAILORING_SPEC §6). The docx exists; it ships with a warning.
TAILORED_LOW_COVERAGE = "tailored_low_coverage"
# Below 50% coverage: no docx was written at all. Not a failure — the tool
# saying this submission isn't worth the cycle.
POOR_FIT_KEYWORD = "poor_fit_keyword"
PREFILLED = "prefilled"
SUBMITTED = "submitted"
OA = "oa"
PHONE = "phone"
ONSITE = "onsite"
OFFER = "offer"
REJECTED = "rejected"
GHOSTED = "ghosted"

ALL_STATUSES = (QUEUED, TAILORED, TAILORED_LOW_COVERAGE, POOR_FIT_KEYWORD, PREFILLED,
                SUBMITTED, OA, PHONE, ONSITE, OFFER, REJECTED, GHOSTED)

# Statuses shown as kanban columns, in order (§14.1). Every status a card can
# hold must appear here, or board() files it into a column nothing renders.
KANBAN_COLUMNS = (TAILORED, TAILORED_LOW_COVERAGE, POOR_FIT_KEYWORD, PREFILLED, SUBMITTED,
                  OA, PHONE, ONSITE, OFFER, REJECTED, GHOSTED)

# Statuses whose resume is good enough to send.
TAILORED_ANY = (TAILORED, TAILORED_LOW_COVERAGE)

# A response from the company (used for response-rate math).
RESPONDED = (OA, PHONE, ONSITE, OFFER, REJECTED)
# Interview pipeline.
ACTIVE = (TAILORED, TAILORED_LOW_COVERAGE, PREFILLED, SUBMITTED, OA, PHONE, ONSITE)
TERMINAL = (OFFER, REJECTED, GHOSTED, POOR_FIT_KEYWORD)

# Any application can be rejected or ghosted at any time; that's reality.
_ALWAYS_ALLOWED = {REJECTED, GHOSTED}

_TRANSITIONS: dict[str, set[str]] = {
    QUEUED: {TAILORED, TAILORED_LOW_COVERAGE, POOR_FIT_KEYWORD},
    TAILORED: {PREFILLED, SUBMITTED, TAILORED_LOW_COVERAGE},   # submitted directly = applied elsewhere
    # A low-coverage resume is still a resume: you may send it knowingly. Re-tailoring
    # after editing resume_base.json can promote it back to TAILORED.
    TAILORED_LOW_COVERAGE: {PREFILLED, SUBMITTED, TAILORED},
    # No docx was written, so there is nothing to prefill or submit. The only way
    # out is to re-tailor — which is what happens once the base resume grows the
    # skills the JD wanted (and the user actually has).
    POOR_FIT_KEYWORD: {TAILORED, TAILORED_LOW_COVERAGE},
    PREFILLED: {SUBMITTED, TAILORED},          # back to tailored = re-tailor
    SUBMITTED: {OA, PHONE, ONSITE, OFFER},
    OA: {PHONE, ONSITE, OFFER},
    PHONE: {ONSITE, OFFER, OA},
    ONSITE: {OFFER, PHONE},
    OFFER: set(),
    REJECTED: set(),
    GHOSTED: {OA, PHONE, ONSITE, OFFER},        # a ghost can wake up
}

FOLLOW_UP_DAYS = 7


class InvalidTransition(ValueError):
    pass


def can_transition(current: str, target: str) -> bool:
    if target not in ALL_STATUSES:
        return False
    if target == current:
        return True
    if target in _ALWAYS_ALLOWED:
        return current not in (OFFER,)  # an accepted offer isn't "rejected" by drag
    return target in _TRANSITIONS.get(current, set())


def transition(conn: sqlite3.Connection, job_id: int, target: str) -> str:
    row = conn.execute("SELECT id, status FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    if row is None:
        raise InvalidTransition(f"no application for job {job_id}")

    current = row["status"]
    if not can_transition(current, target):
        raise InvalidTransition(f"cannot move {current} → {target}")

    now = db.utcnow()
    if target == SUBMITTED:
        conn.execute(
            "UPDATE applications SET status=?, last_updated=?, submitted_at=COALESCE(submitted_at, ?) WHERE id=?",
            (target, now, now, row["id"]),
        )
    else:
        conn.execute("UPDATE applications SET status=?, last_updated=? WHERE id=?", (target, now, row["id"]))
    conn.commit()
    return target


def days_since(iso_timestamp: str | None) -> int | None:
    if not iso_timestamp:
        return None
    try:
        stamp = datetime.strptime(iso_timestamp[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return (date.today() - stamp).days


def needs_follow_up(status: str, submitted_at: str | None) -> bool:
    """Submitted more than a week ago with no response yet (§14.1)."""
    if status != SUBMITTED:
        return False
    days = days_since(submitted_at)
    return days is not None and days > FOLLOW_UP_DAYS


def board(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """Applications grouped into kanban columns, newest first."""
    rows = conn.execute(
        "SELECT a.*, j.company, j.title, j.track, j.url FROM applications a "
        "JOIN jobs j ON j.id = a.job_id ORDER BY a.last_updated DESC"
    ).fetchall()

    columns: dict[str, list[dict]] = {status: [] for status in KANBAN_COLUMNS}
    for row in rows:
        card = dict(row)
        card["days_since_submitted"] = days_since(row["submitted_at"])
        card["needs_follow_up"] = needs_follow_up(row["status"], row["submitted_at"])
        columns.setdefault(row["status"], []).append(card)
    return columns


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
