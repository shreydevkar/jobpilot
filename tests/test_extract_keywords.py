"""Keyword extraction and its cache (KEYWORD_TAILORING_SPEC §1)."""

from __future__ import annotations

import json

import pytest

from jobpilot.llm import ClaudeCLI
from jobpilot.tailor import extract_keywords

RESPONSE = {
    "must_have_keywords": ["Python", "SQL", "Node.js"],
    "important_keywords": ["distributed systems", "REST APIs"],
    "nice_to_have_keywords": ["Kubernetes"],
    "ats_phrases": ["Bachelor's degree in Computer Science", "3+ years experience"],
    "synonyms": {"deep learning frameworks": ["PyTorch", "TensorFlow"]},
}

JD = "We want Python, SQL, Node.js. Bachelor's degree in Computer Science required."


def cli_returning(payload, calls: list | None = None) -> ClaudeCLI:
    def runner(prompt, tier):
        if calls is not None:
            calls.append(prompt)
        return payload if isinstance(payload, str) else json.dumps(payload)
    return ClaudeCLI(runner=runner)


@pytest.fixture
def job(conn):
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, ingested_at) "
        "VALUES (1,'greenhouse','x','Acme','SWE','https://x/1',?,'2026-07-01')",
        (JD,),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM jobs WHERE id = 1").fetchone())


def test_extract_maps_response_to_buckets():
    profile = extract_keywords.extract(JD, cli_returning(RESPONSE))
    assert profile["must_have"] == ["Python", "SQL", "Node.js"]
    assert profile["important"] == ["distributed systems", "REST APIs"]
    assert profile["nice_to_have"] == ["Kubernetes"]
    # "3+ years experience" is dropped: see TestUnmatchableTerms.
    assert profile["ats_phrases"] == ["Bachelor's degree in Computer Science"]
    assert profile["synonyms"]["deep learning frameworks"] == ["PyTorch", "TensorFlow"]


class TestUnmatchableTerms:
    """A term no honest resume can contain still lands in the coverage denominator,
    so it drags the score toward the §6 gate and gets a perfectly good resume
    refused. On job 1963 these were 48% of the total weight; on 2937 they pushed
    the achievable ceiling to 47%, below the 50% gate — no resume could ever pass."""

    def _phrases(self, **buckets):
        return extract_keywords.parse({f"{k}": v for k, v in buckets.items()})

    def test_duration_requirements_are_dropped(self):
        p = self._phrases(ats_phrases=["8+ years of hands-on data science experience",
                                       "5-10 years in analytics", "3+ years experience"],
                          must_have_keywords=["10 years of Python"])
        assert p["ats_phrases"] == []
        assert p["must_have"] == []

    def test_the_skill_inside_a_duration_requirement_still_counts(self):
        """We drop the phrase, not the keyword — 'data science' must survive on its own."""
        p = self._phrases(must_have_keywords=["data science"],
                          ats_phrases=["8+ years of hands-on data science experience"])
        assert p["must_have"] == ["data science"]

    def test_conjoined_ats_phrases_are_dropped(self):
        """An ATS phrase is ONE literal string. 'SQL and Python' matches nothing."""
        p = self._phrases(ats_phrases=["production-quality SQL and Python",
                                       "experimentation or causal-inference practice"])
        assert p["ats_phrases"] == []

    def test_conjunctions_are_allowed_outside_ats_phrases(self):
        """'research and development' is a real domain term, not a joined pair."""
        p = self._phrases(important_keywords=["research and development"])
        assert p["important"] == ["research and development"]

    def test_prose_longer_than_six_words_is_dropped(self):
        p = self._phrases(must_have_keywords=[
            "Experience serving as primary data voice where questions were undefined",
            "causal inference",
        ])
        assert p["must_have"] == ["causal inference"]

    def test_real_keywords_survive(self):
        p = self._phrases(ats_phrases=["metrics framework", "internal tooling",
                                       "Bachelor's degree in Computer Science"])
        assert p["ats_phrases"] == ["metrics framework", "internal tooling",
                                    "Bachelor's degree in Computer Science"]

    def test_generic_soft_skills_are_dropped(self):
        """Every candidate claims these and no resume states them literally, so they
        are pure denominator — they only push the score toward the gate."""
        p = self._phrases(must_have_keywords=["Communication", "problem-solving", "Python"],
                          ats_phrases=["attention to detail", "culture carrier",
                                       "Analytical skills", "organizational skills"])
        assert p["must_have"] == ["Python"]
        assert p["ats_phrases"] == []

    def test_a_named_practice_is_not_a_soft_skill(self):
        p = self._phrases(important_keywords=["technical writing", "incident response"])
        assert p["important"] == ["technical writing", "incident response"]


class TestAtsPhraseCap:
    def test_ats_phrases_cannot_take_over_the_denominator(self):
        """A model that dumps 19 phrases here (weight 3.0, same as must_have) drove one
        real JD's achievable ceiling to 9.5% — below the 50% gate. Cap holds regardless."""
        raw = {"ats_phrases": [f"Certification {i}" for i in range(19)]}
        assert len(extract_keywords.parse(raw)["ats_phrases"]) == extract_keywords.MAX_ATS_PHRASES


def test_original_casing_is_preserved():
    """§1: 'Node.js' not 'nodejs'. The casing is what the ATS matches on."""
    profile = extract_keywords.extract(JD, cli_returning(RESPONSE))
    assert "Node.js" in profile["must_have"]


def test_duplicate_terms_are_deduped_case_insensitively():
    profile = extract_keywords.parse({"must_have_keywords": ["Python", "python", "PYTHON", "SQL"]})
    assert profile["must_have"] == ["Python", "SQL"]


def test_garbage_response_yields_an_empty_profile_not_a_crash():
    profile = extract_keywords.extract(JD, cli_returning("not json at all"))
    assert profile == extract_keywords.EMPTY
    assert extract_keywords.is_empty(profile)


def test_store_and_load_round_trip(conn, job):
    profile = extract_keywords.extract(JD, cli_returning(RESPONSE))
    extract_keywords.store(conn, 1, profile, JD)
    assert extract_keywords.load(conn, 1) == profile


def test_row_is_written_for_the_job(conn, job):
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE))
    row = conn.execute("SELECT * FROM keyword_profiles WHERE job_id = 1").fetchone()
    assert row is not None
    assert json.loads(row["must_have"]) == ["Python", "SQL", "Node.js"]


def test_same_jd_is_never_re_extracted(conn, job):
    calls: list = []
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    assert len(calls) == 1  # §1: cache by JD hash


def test_changed_jd_forces_re_extraction(conn, job):
    calls: list = []
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    job["description"] = JD + " Also Rust."
    extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    assert len(calls) == 2


def test_job_with_no_jd_costs_no_call(conn, job):
    calls: list = []
    job["description"] = None
    profile = extract_keywords.get_or_extract(conn, job, cli_returning(RESPONSE, calls))
    assert calls == []
    assert extract_keywords.is_empty(profile)
