"""Phase 2 scoring pipeline: pre-filter -> fetch JD -> route track -> analyze
(sponsorship + requirements) -> compute fit.

Order matters for cost. The regex pre-filter runs before any HTTP or CLI work,
JDs are analyzed in batches (§10.1 / Phase 2.5), and progress commits per job so
a QuotaExhausted abort keeps everything already done.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from jobpilot import db
from jobpilot.config import load_location_tiers, load_profile, load_scoring_weights
from jobpilot.llm import ClaudeCLI, QuotaExhausted
from jobpilot.score import (
    batch_analyzer,
    fit_scorer,
    requirements_extractor,
    sponsorship_classifier,
    title_filter,
    track_router,
)
from jobpilot.score.jd_fetcher import JDFetcher


@dataclass
class ScoreStats:
    scored: int = 0
    excluded: int = 0
    reused: int = 0  # scored from a stored analysis, no LLM call
    jd_fetched: int = 0
    jd_missing: int = 0
    cli_calls: int = 0
    aborted: str | None = None
    errors: list[str] = field(default_factory=list)


def select_jobs(conn: sqlite3.Connection, rescore_all: bool, track: str | None, limit: int) -> list[sqlite3.Row]:
    where, params = [], []
    if not rescore_all:
        where.append("fit_score IS NULL")
    if track:
        where.append("track = ?")
        params.append(track)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return conn.execute(
        f"SELECT * FROM jobs {clause} ORDER BY posted_at DESC, id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()


def stored_analysis(conn: sqlite3.Connection, job: dict) -> dict | None:
    """Rebuild a previous LLM analysis from the DB, or None if never analyzed.

    Requirements are a property of the job description, not of the user's skills
    or weights. Re-scoring must therefore never re-ask the model.
    """
    if not job.get("analyzed_at"):
        return None

    rows = conn.execute(
        "SELECT kind, text, category FROM requirements WHERE job_id = ?", (job["id"],)
    ).fetchall()
    analysis: dict = {"must_have": [], "nice_to_have": [], "disqualifiers": []}
    for r in rows:
        key = "disqualifiers" if r["kind"] == "disqualifier" else r["kind"]
        analysis.setdefault(key, []).append({"text": r["text"], "category": r["category"]})

    analysis["seniority_level"] = job.get("seniority_level")
    analysis["years_experience_required"] = job.get("years_experience")
    analysis["sponsorship"] = job.get("sponsorship_status") or "unknown"
    return analysis


def _persist(conn: sqlite3.Connection, job: dict, analysis: dict, profile: dict,
             weights: dict, tiers: dict, store_requirements: bool = True) -> None:
    requirements = {k: analysis.get(k, []) for k in ("must_have", "nice_to_have", "disqualifiers")}
    requirements["years_experience_required"] = analysis.get("years_experience_required")
    requirements["seniority_level"] = analysis.get("seniority_level")

    if store_requirements and job["description"]:
        requirements_extractor.store(conn, job["id"], requirements)
        conn.execute(
            "UPDATE jobs SET seniority_level = ?, years_experience = ?, analyzed_at = ? WHERE id = ?",
            (requirements["seniority_level"], requirements["years_experience_required"],
             db.utcnow(), job["id"]),
        )

    fit, reasoning = fit_scorer.score_job(job, requirements, profile, weights, tiers)
    conn.execute(
        "UPDATE jobs SET track = ?, sponsorship_status = ?, fit_score = ?, fit_reasoning = ? WHERE id = ?",
        (job["track"], job["sponsorship_status"], fit, reasoning, job["id"]),
    )
    conn.commit()


def run(
    conn: sqlite3.Connection,
    limit: int = 50,
    rescore_all: bool = False,
    track: str | None = None,
    fetch_jds: bool = True,
    batch_size: int = batch_analyzer.DEFAULT_BATCH_SIZE,
    reanalyze: bool = False,
    cli: ClaudeCLI | None = None,
    fetcher: JDFetcher | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> ScoreStats:
    profile = load_profile()
    weights = load_scoring_weights()
    tiers = load_location_tiers()
    cli = cli or ClaudeCLI(conn=conn)
    fetcher = fetcher or (JDFetcher() if fetch_jds else None)
    exclusions = profile.get("exclusions", [])
    stats = ScoreStats()

    candidates = select_jobs(conn, rescore_all, track, limit)
    pending: list[dict] = []

    # Pass 1: pre-filter and gather JD text. No LLM calls here.
    for i, row in enumerate(candidates):
        job = dict(row)
        if on_progress:
            on_progress(i + 1, len(candidates), f"{job['company']} — {job['title'][:45]}")

        reason = title_filter.exclusion_reason(job["title"], exclusions)
        if reason:
            conn.execute(
                "UPDATE jobs SET track = 'other', fit_score = 0.0, fit_reasoning = ? WHERE id = ?",
                (f"excluded before scoring: {reason}", job["id"]),
            )
            conn.commit()
            stats.excluded += 1
            continue

        if not job["description"] and fetcher is not None:
            try:
                fetched = fetcher.fetch(job["url"])
            except Exception:
                fetched = None
            if fetched:
                conn.execute("UPDATE jobs SET description = ? WHERE id = ?", (fetched, job["id"]))
                conn.commit()
                job["description"] = fetched
                stats.jd_fetched += 1
        if not job["description"]:
            stats.jd_missing += 1

        job["track"] = track_router.route(job["title"])
        pending.append(job)

    # Pass 2: LLM analysis, batched. Two classes of job need no LLM at all:
    # those with no JD text, and those already analyzed (re-score reuses it).
    no_jd, cached, with_jd = [], [], []
    for job in pending:
        if not job["description"]:
            no_jd.append(job)
        elif not reanalyze and (analysis := stored_analysis(conn, job)) is not None:
            cached.append((job, analysis))
        else:
            with_jd.append(job)

    for job in no_jd:
        job["sponsorship_status"] = job["sponsorship_status"] or "unknown"
        _persist(conn, job, {}, profile, weights, tiers)
        stats.scored += 1

    for job, analysis in cached:
        job["sponsorship_status"] = job["sponsorship_status"] or analysis.get("sponsorship") or "unknown"
        _persist(conn, job, analysis, profile, weights, tiers, store_requirements=False)
        stats.reused += 1
        stats.scored += 1

    try:
        for group in batch_analyzer.chunk(with_jd, batch_size):
            try:
                results = batch_analyzer.analyze_batch(group, cli)
            except QuotaExhausted:
                raise
            except Exception as exc:
                stats.errors.append(f"batch of {len(group)}: {type(exc).__name__}")
                results = [None] * len(group)

            for job, analysis in zip(group, results):
                try:
                    if analysis is None:
                        # Batch dropped this one — fall back to single-job calls.
                        analysis = requirements_extractor.extract(job["description"], cli)
                        analysis["sponsorship"] = sponsorship_classifier.classify(
                            job["description"], cli, job_id=job["id"]
                        )
                    if not job["sponsorship_status"]:
                        # Heuristic overrides the LLM when it is confident (§10).
                        heuristic = sponsorship_classifier.classify_heuristic(job["description"])
                        job["sponsorship_status"] = heuristic or analysis.get("sponsorship") or "unknown"
                    _persist(conn, job, analysis, profile, weights, tiers)
                    stats.scored += 1
                except QuotaExhausted:
                    raise
                except Exception as exc:
                    conn.rollback()
                    stats.errors.append(f"job {job['id']}: {type(exc).__name__}")
    except QuotaExhausted as exc:
        conn.commit()
        stats.aborted = str(exc)

    stats.cli_calls = cli.calls_made
    if fetcher is not None:
        fetcher.close()
    return stats
