"""SQL behind the Jobs page: filters (§14.2) and the seven sort options (§14.3).

The sponsorship default lives here, not in the template: `sponsors` + `unknown`
checked, `no_sponsorship` unchecked (§14.4). An F-1 student should never have to
remember to set it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

DEFAULT_SPONSORSHIP = ("sponsors", "unknown")
ALL_SPONSORSHIP = ("sponsors", "unknown", "no_sponsorship")
ALL_TRACKS = ("swe", "ds", "finance", "other")

# §14.3 also lists "Deadline soonest". It is deliberately absent: nothing
# populates jobs.deadline yet, so the option would silently sort by fit and
# quietly lie. Add it back when a deadline extractor lands.
SORT_OPTIONS = {
    "fit": "Fit score, highest first",
    "fit_per_track": "Fit score, best per track",
    "newest": "Newest posted",
    "sponsorship": "Best sponsorship signal",
    "company": "Company A→Z",
    "referral": "Referral priority",
}
DEFAULT_SORT = "fit"

POSTED_WITHIN_DAYS = {"1d": 1, "3d": 3, "7d": 7, "30d": 30, "any": None}


@dataclass
class JobFilters:
    sponsorship: tuple[str, ...] = DEFAULT_SPONSORSHIP
    tracks: tuple[str, ...] = ALL_TRACKS
    locations: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    min_score: float = 60.0
    keyword: str = ""
    posted_within: str = "any"
    hide_applied: bool = True
    hide_dismissed: bool = True
    sort: str = DEFAULT_SORT
    limit: int = 100
    referral_companies: tuple[str, ...] = field(default=())


def _order_clause(sort: str) -> str:
    if sort == "newest":
        return "ORDER BY j.posted_at DESC NULLS LAST, j.id DESC"
    if sort == "company":
        return "ORDER BY j.company COLLATE NOCASE ASC, j.fit_score DESC"
    if sort == "sponsorship":
        # sponsors > unknown > no_sponsorship, then fit within each group.
        return """ORDER BY CASE j.sponsorship_status
                    WHEN 'sponsors' THEN 0 WHEN 'unknown' THEN 1 ELSE 2 END,
                  j.fit_score DESC"""
    if sort == "deadline":
        # Only some JDs carry a deadline; those without sort last.
        return "ORDER BY j.deadline IS NULL, j.deadline ASC, j.fit_score DESC"
    if sort == "referral":
        return "ORDER BY is_referral DESC, j.fit_score DESC"
    if sort == "fit_per_track":
        # Interleave: rank within each track, then take rank 1 of every track,
        # then rank 2, and so on — so one category can't flood the page.
        return "ORDER BY track_rank ASC, j.fit_score DESC"
    return "ORDER BY j.fit_score DESC NULLS LAST, j.id DESC"


def build_query(f: JobFilters) -> tuple[str, list]:
    where = ["1=1"]
    params: list = []

    sponsorship = f.sponsorship or DEFAULT_SPONSORSHIP
    placeholders = ",".join("?" * len(sponsorship))
    # A NULL status means "not yet classified" — treat it as unknown.
    where.append(f"COALESCE(j.sponsorship_status, 'unknown') IN ({placeholders})")
    params.extend(sponsorship)

    if f.tracks and set(f.tracks) != set(ALL_TRACKS):
        placeholders = ",".join("?" * len(f.tracks))
        where.append(f"COALESCE(j.track, 'other') IN ({placeholders})")
        params.extend(f.tracks)

    if f.sources:
        placeholders = ",".join("?" * len(f.sources))
        where.append(f"j.source IN ({placeholders})")
        params.extend(f.sources)

    if f.locations:
        clauses = []
        for loc in f.locations:
            if loc.lower() == "remote":
                clauses.append("(j.remote = 1 OR LOWER(j.location) LIKE '%remote%')")
            else:
                clauses.append("LOWER(j.location) LIKE ?")
                params.append(f"%{loc.lower()}%")
        where.append("(" + " OR ".join(clauses) + ")")

    if f.min_score is not None:
        where.append("COALESCE(j.fit_score, 0) >= ?")
        params.append(f.min_score)

    if f.keyword:
        where.append("(j.title LIKE ? OR j.description LIKE ? OR j.company LIKE ?)")
        like = f"%{f.keyword}%"
        params.extend([like, like, like])

    days = POSTED_WITHIN_DAYS.get(f.posted_within)
    if days:
        where.append("j.posted_at >= ?")
        params.append((date.today() - timedelta(days=days)).isoformat())

    if f.hide_applied:
        where.append("NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id "
                     "AND a.status NOT IN ('rejected', 'ghosted'))")
    if f.hide_dismissed:
        where.append("COALESCE(j.dismissed, 0) = 0")

    referral_case = "0"
    if f.referral_companies:
        placeholders = ",".join("?" * len(f.referral_companies))
        referral_case = f"CASE WHEN LOWER(j.company) IN ({placeholders}) THEN 1 ELSE 0 END"

    select = f"""
        SELECT j.*, {referral_case} AS is_referral,
               ROW_NUMBER() OVER (PARTITION BY COALESCE(j.track, 'other')
                                  ORDER BY j.fit_score DESC) AS track_rank
        FROM jobs j
        WHERE {' AND '.join(where)}
        {_order_clause(f.sort)}
        LIMIT ?
    """
    # referral params bind before the WHERE params: they appear first in the SELECT.
    final_params = [*(c.lower() for c in f.referral_companies), *params, f.limit]
    return select, final_params


def list_jobs(conn: sqlite3.Connection, f: JobFilters) -> list[sqlite3.Row]:
    sql, params = build_query(f)
    return conn.execute(sql, params).fetchall()


def distinct_locations(conn: sqlite3.Connection, limit: int = 25) -> list[str]:
    rows = conn.execute(
        "SELECT location, COUNT(*) n FROM jobs WHERE location IS NOT NULL AND location != '' "
        "GROUP BY location ORDER BY n DESC LIMIT ?", (limit,)
    ).fetchall()
    return [r["location"] for r in rows]


def distinct_sources(conn: sqlite3.Connection) -> list[str]:
    return [r["source"] for r in conn.execute("SELECT DISTINCT source FROM jobs ORDER BY source")]


def stats(conn: sqlite3.Connection) -> dict:
    week_ago = (date.today() - timedelta(days=7)).isoformat()
    four_weeks = (date.today() - timedelta(days=28)).isoformat()

    new_matches = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE ingested_at >= ? AND COALESCE(fit_score,0) >= 60 "
        "AND COALESCE(sponsorship_status,'unknown') != 'no_sponsorship'", (week_ago,)
    ).fetchone()[0]
    sent = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE submitted_at >= ?", (week_ago,)
    ).fetchone()[0]
    submitted_4w = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE submitted_at >= ?", (four_weeks,)
    ).fetchone()[0]
    responded_4w = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE submitted_at >= ? "
        "AND status IN ('oa','phone','onsite','offer','rejected')", (four_weeks,)
    ).fetchone()[0]
    interviews = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE status IN ('oa','phone','onsite')"
    ).fetchone()[0]

    return {
        "new_matches": new_matches,
        "applications_sent": sent,
        "response_rate": round(100 * responded_4w / submitted_4w) if submitted_4w else None,
        "interviews": interviews,
        "total_jobs": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
        "scored_jobs": conn.execute("SELECT COUNT(*) FROM jobs WHERE fit_score IS NOT NULL").fetchone()[0],
    }


def needs_review(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    """High-scoring jobs whose sponsorship is still unknown — worth a manual call."""
    return conn.execute(
        "SELECT * FROM jobs WHERE COALESCE(sponsorship_status,'unknown') = 'unknown' "
        "AND COALESCE(fit_score,0) >= 65 AND COALESCE(dismissed,0) = 0 "
        "ORDER BY fit_score DESC LIMIT ?", (limit,)
    ).fetchall()


def active_applications(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT a.*, j.company, j.title FROM applications a JOIN jobs j ON j.id = a.job_id "
        "WHERE a.status IN ('tailored','prefilled','submitted','oa','phone','onsite') "
        "ORDER BY a.last_updated DESC"
    ).fetchall()


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def get_requirements(conn: sqlite3.Connection, job_id: int) -> dict[str, list[sqlite3.Row]]:
    rows = conn.execute("SELECT * FROM requirements WHERE job_id = ?", (job_id,)).fetchall()
    grouped: dict[str, list] = {"must_have": [], "nice_to_have": [], "disqualifier": []}
    for r in rows:
        grouped.setdefault(r["kind"], []).append(r)
    return grouped
