"""Re-scoring must never re-ask the model: extracted requirements describe the
job description, not the user's skills or weights."""

import json

import pytest

from conftest import fast_cli
from jobpilot.score import batch_analyzer, pipeline

ANALYSIS = [{
    "index": 0,
    "sponsorship": "sponsors",
    "must_have": [{"text": "Python", "category": "skill"}],
    "nice_to_have": [{"text": "Kubernetes", "category": "skill"}],
    "disqualifiers": [],
    "years_experience_required": 0,
    "seniority_level": "new_grad",
}]


@pytest.fixture
def seeded(conn, monkeypatch):
    monkeypatch.setattr(pipeline, "load_profile", lambda: {
        "skills": {"languages": {"strong": ["Python"]}},
        "exclusions": [],
    })
    monkeypatch.setattr(pipeline, "load_scoring_weights", lambda: {
        "swe": {"skill_match": 0.5, "seniority_match": 0.2, "sponsorship_match": 0.2, "location_match": 0.1}
    })
    monkeypatch.setattr(pipeline, "load_location_tiers", lambda: {
        "fallback_tier": 0.15,
        "locations": {"Boston": {"default": 1.0, "aliases": ["Boston", "Boston, MA"]}},
    })
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, "
        "location, ingested_at) VALUES (1,'greenhouse','x','Acme','Software Engineer',"
        "'https://x/1','Python required. About the role: you will build things.','Boston, MA','2026-07-01')"
    )
    conn.commit()
    return conn


def test_first_score_calls_the_model_and_stores_analysis(seeded):
    cli = fast_cli(lambda p, t: json.dumps(ANALYSIS))
    stats = pipeline.run(seeded, limit=10, fetch_jds=False, cli=cli)

    assert stats.scored == 1 and stats.reused == 0
    assert cli.calls_made == 1

    row = seeded.execute("SELECT * FROM jobs WHERE id=1").fetchone()
    assert row["fit_score"] > 0
    assert row["sponsorship_status"] == "sponsors"
    assert row["seniority_level"] == "new_grad"
    assert row["years_experience"] == 0
    assert row["analyzed_at"]
    assert seeded.execute("SELECT COUNT(*) FROM requirements WHERE job_id=1").fetchone()[0] == 2


def test_rescore_reuses_stored_analysis_with_zero_cli_calls(seeded):
    pipeline.run(seeded, limit=10, fetch_jds=False, cli=fast_cli(lambda p, t: json.dumps(ANALYSIS)))
    before = seeded.execute("SELECT fit_score FROM jobs WHERE id=1").fetchone()[0]

    def explode(prompt, tier):
        raise AssertionError("re-score must not call the model")

    stats = pipeline.run(seeded, limit=10, rescore_all=True, fetch_jds=False, cli=fast_cli(explode))
    assert stats.reused == 1 and stats.scored == 1
    after = seeded.execute("SELECT fit_score FROM jobs WHERE id=1").fetchone()[0]
    assert after == before  # same inputs, same score


def test_rescore_picks_up_new_skills_without_the_model(seeded, monkeypatch):
    pipeline.run(seeded, limit=10, fetch_jds=False, cli=fast_cli(lambda p, t: json.dumps(ANALYSIS)))
    before = seeded.execute("SELECT fit_score FROM jobs WHERE id=1").fetchone()[0]

    # The user learns Kubernetes: coverage rises, and no CLI call is needed.
    monkeypatch.setattr(pipeline, "load_profile", lambda: {
        "skills": {"languages": {"strong": ["Python"]}, "tools": ["Kubernetes"]},
        "exclusions": [],
    })
    pipeline.run(seeded, limit=10, rescore_all=True, fetch_jds=False,
                 cli=fast_cli(lambda p, t: pytest.fail("no model call expected")))
    after = seeded.execute("SELECT fit_score FROM jobs WHERE id=1").fetchone()[0]
    assert after > before


def test_reanalyze_flag_forces_a_fresh_model_call(seeded):
    pipeline.run(seeded, limit=10, fetch_jds=False, cli=fast_cli(lambda p, t: json.dumps(ANALYSIS)))
    cli = fast_cli(lambda p, t: json.dumps(ANALYSIS))
    stats = pipeline.run(seeded, limit=10, rescore_all=True, reanalyze=True, fetch_jds=False, cli=cli)
    assert stats.reused == 0
    assert cli.calls_made == 1


def test_migration_backfills_analyzed_at(conn):
    """Rows scored before the column existed must not be re-analyzed."""
    from jobpilot import db

    conn.execute("UPDATE jobs SET analyzed_at = NULL")
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, "
        "ingested_at, fit_score) VALUES (7,'g','y','Old','SWE','https://x/7','A real JD.','2026-01-01', 55.0)"
    )
    conn.commit()
    db._migrate(conn)
    conn.commit()
    assert conn.execute("SELECT analyzed_at FROM jobs WHERE id=7").fetchone()[0] == "2026-01-01"


def test_title_filtered_job_never_reaches_the_model(seeded):
    seeded.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, ingested_at) "
        "VALUES (2,'g','z','Acme','Senior Staff Engineer','https://x/2','JD text here.','2026-07-01')"
    )
    seeded.commit()
    cli = fast_cli(lambda p, t: json.dumps(ANALYSIS))
    stats = pipeline.run(seeded, limit=10, fetch_jds=False, cli=cli)
    assert stats.excluded == 1
    row = seeded.execute("SELECT fit_score, fit_reasoning FROM jobs WHERE id=2").fetchone()
    assert row["fit_score"] == 0.0 and "senior-level title" in row["fit_reasoning"]
