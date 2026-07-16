import json
from pathlib import Path

from jobpilot.llm import ClaudeCLI
from jobpilot.score import fit_scorer, requirements_extractor, track_router

FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = {
    "skills": {
        "languages": ["Python", "SQL"],
        "libraries": ["pandas", "FastAPI"],
        "domains": ["energy", "machine learning"],
    },
}
TIERS = {
    "fallback_tier": 0.15,
    "locations": {
        "Boston": {"default": 1.0, "aliases": ["Boston", "Boston, MA"]},
        "New York": {"default": 1.0, "aliases": ["New York", "NYC"]},
        "San Francisco": {"default": 1.0, "aliases": ["San Francisco", "SF"]},
        "Remote": {"default": 0.9, "aliases": ["Remote", "US Remote"]},
    },
}
WEIGHTS = {
    "swe": {"skill_match": 0.35, "seniority_match": 0.20, "sponsorship_match": 0.20,
            "location_match": 0.10, "domain_bonus": 0.15},
    "ds": {"skill_match": 0.40, "ml_project_relevance": 0.20, "sponsorship_match": 0.20,
           "seniority_match": 0.10, "location_match": 0.10},
}

REQS_SWE = {
    "must_have": [
        {"text": "Strong fundamentals in Python and SQL", "category": "skill"},
        {"text": "BS in Computer Science", "category": "education"},
    ],
    "nice_to_have": [{"text": "experience with Kubernetes", "category": "skill"}],
    "disqualifiers": [],
    "years_experience_required": 0,
    "seniority_level": "new_grad",
}


def test_track_router():
    assert track_router.route("Software Engineer, New Grad") == "swe"
    assert track_router.route("Data Scientist I") == "ds"
    assert track_router.route("Machine Learning Engineer") == "ds"
    assert track_router.route("Project Finance Analyst") == "finance"
    assert track_router.route("Quantitative Researcher") == "finance"
    assert track_router.route("Barista") == "other"


def test_score_in_range_and_reasoning_present():
    job = {"title": "Software Engineer, New Grad", "location": "San Francisco, CA",
           "remote": 0, "track": "swe", "sponsorship_status": "sponsors", "description": ""}
    fit, reasoning = fit_scorer.score_job(job, REQS_SWE, PROFILE, WEIGHTS, TIERS)
    assert 0 <= fit <= 100
    assert fit >= 70  # new-grad + sponsors + preferred location + python/sql matched
    assert "skill_match" in reasoning and "missing skills" in reasoning


def test_sponsors_outscores_no_sponsorship():
    base = {"title": "Software Engineer, New Grad", "location": "Boston, MA",
            "remote": 0, "track": "swe", "description": ""}
    fit_sponsors, _ = fit_scorer.score_job({**base, "sponsorship_status": "sponsors"}, REQS_SWE, PROFILE, WEIGHTS, TIERS)
    fit_none, _ = fit_scorer.score_job({**base, "sponsorship_status": "no_sponsorship"}, REQS_SWE, PROFILE, WEIGHTS, TIERS)
    fit_unknown, _ = fit_scorer.score_job({**base, "sponsorship_status": "unknown"}, REQS_SWE, PROFILE, WEIGHTS, TIERS)
    assert fit_sponsors > fit_unknown > fit_none


def test_senior_title_scores_low_on_seniority():
    job = {"title": "Senior Staff Software Engineer", "location": "Boston, MA",
           "remote": 0, "track": "swe", "sponsorship_status": "sponsors", "description": ""}
    reqs = {"must_have": [], "nice_to_have": [], "disqualifiers": [],
            "years_experience_required": None, "seniority_level": None}
    fit, reasoning = fit_scorer.score_job(job, reqs, PROFILE, WEIGHTS, TIERS)
    assert "seniority_match: 0.00" in reasoning


def test_requirements_extractor_parses_and_stores(conn):
    canned = json.dumps(REQS_SWE)
    cli = ClaudeCLI(runner=lambda p, t: canned)
    jd = (FIXTURES / "sample_jd_swe.txt").read_text(encoding="utf-8")
    reqs = requirements_extractor.extract(jd, cli)
    assert reqs["seniority_level"] == "new_grad"
    assert len(reqs["must_have"]) == 2

    conn.execute(
        "INSERT INTO jobs (source, external_id, company, title, url, ingested_at) "
        "VALUES ('t', 'x', 'Acme', 'SWE', 'http://x', '2026-01-01')"
    )
    job_id = conn.execute("SELECT id FROM jobs").fetchone()["id"]
    requirements_extractor.store(conn, job_id, reqs)
    rows = conn.execute("SELECT kind, COUNT(*) n FROM requirements GROUP BY kind ORDER BY kind").fetchall()
    assert {(r["kind"], r["n"]) for r in rows} == {("must_have", 2), ("nice_to_have", 1)}
    # Re-store is idempotent (re-score replaces rows).
    requirements_extractor.store(conn, job_id, reqs)
    assert conn.execute("SELECT COUNT(*) FROM requirements").fetchone()[0] == 3


def test_extractor_recovers_from_markdown_fences():
    fenced = "```json\n" + json.dumps(REQS_SWE) + "\n```"
    cli = ClaudeCLI(runner=lambda p, t: fenced)
    reqs = requirements_extractor.extract("some jd", cli)
    assert reqs["seniority_level"] == "new_grad"
