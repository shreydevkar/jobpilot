from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from jobpilot.config import ConfigError, load_profile
from jobpilot.dashboard import queries
from jobpilot.dashboard.app import templates

router = APIRouter()


def _referral_companies() -> tuple[str, ...]:
    try:
        profile = load_profile()
    except ConfigError:
        return ()
    return tuple(r.get("company", "") for r in profile.get("referrals", []) if r.get("company"))


@router.get("/jobs", response_class=HTMLResponse)
def jobs(
    request: Request,
    sponsorship: list[str] = Query(None),
    track: list[str] = Query(None),
    source: list[str] = Query(None),
    min_score: float = Query(60.0),
    keyword: str = Query(""),
    posted_within: str = Query("any"),
    hide_applied: bool = Query(False),
    hide_dismissed: bool = Query(False),
    sort: str = Query(queries.DEFAULT_SORT),
    limit: int = Query(100, le=500),
):
    conn = request.state.db

    # A GET with no query string is a fresh page load — apply the F-1-safe
    # defaults (§14.4). Once the user submits the form, unchecked boxes are
    # absent from the query string and must be honored as "off", not re-defaulted.
    fresh = not request.query_params
    if fresh:
        sponsorship = list(queries.DEFAULT_SPONSORSHIP)
        track = list(queries.ALL_TRACKS)
        hide_applied = hide_dismissed = True

    filters = queries.JobFilters(
        sponsorship=tuple(sponsorship or queries.DEFAULT_SPONSORSHIP),
        tracks=tuple(track or queries.ALL_TRACKS),
        sources=tuple(source or ()),
        min_score=min_score,
        keyword=keyword.strip(),
        posted_within=posted_within,
        hide_applied=hide_applied,
        hide_dismissed=hide_dismissed,
        sort=sort if sort in queries.SORT_OPTIONS else queries.DEFAULT_SORT,
        limit=limit,
        referral_companies=_referral_companies(),
    )

    # Values the sort dropdown must carry forward so changing sort keeps filters.
    carry = {
        "sponsorship": list(filters.sponsorship),
        "track": list(filters.tracks),
        "source": list(filters.sources),
        "min_score": [str(int(filters.min_score))],
        "keyword": [filters.keyword] if filters.keyword else [],
        "posted_within": [filters.posted_within],
        "hide_applied": ["1"] if filters.hide_applied else [],
        "hide_dismissed": ["1"] if filters.hide_dismissed else [],
    }

    return templates.TemplateResponse(
        request,
        "jobs.html",
        {
            "active_page": "jobs",
            "today": date.today().strftime("%b %d, %Y"),
            "jobs": queries.list_jobs(conn, filters),
            "filters": filters,
            "carry": carry,
            "sort_options": queries.SORT_OPTIONS,
            "all_tracks": queries.ALL_TRACKS,
            "all_sources": queries.distinct_sources(conn),
        },
    )
