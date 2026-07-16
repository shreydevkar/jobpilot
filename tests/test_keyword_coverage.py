"""Coverage scoring and the §6 gate (KEYWORD_TAILORING_SPEC §5, §6)."""

from __future__ import annotations

import pytest

from jobpilot.tailor import keyword_coverage as kc

PROFILE = {
    "must_have": ["Python", "SQL"],
    "important": ["machine learning"],
    "nice_to_have": ["Kubernetes"],
    "ats_phrases": ["Bachelor's degree in Computer Science"],
    "synonyms": {"machine learning": ["ML", "deep learning"]},
}


class TestMatching:
    def test_whole_word_only(self):
        assert kc.contains("I write Python daily", "Python")
        assert not kc.contains("Pythonic code", "Python")  # substring is not a match

    def test_case_insensitive(self):
        assert kc.contains("PYTHON and sql", "Python")
        assert kc.contains("PYTHON and sql", "SQL")

    def test_terms_ending_in_non_word_characters(self):
        r"""\b would make these unmatchable: \bC++\b can never fire."""
        assert kc.contains("Built in C++ and C", "C++")
        assert kc.contains("A Node.js service", "Node.js")

    def test_dotted_term_does_not_match_a_longer_token(self):
        assert not kc.contains("parsed node.json files", "Node.js")

    def test_multi_word_phrases_match_as_substrings(self):
        assert kc.contains("Holds a Bachelor's degree in Computer Science from BU",
                           "Bachelor's degree in Computer Science")


class TestPlurals:
    """A JD's 'pipelines' and a resume's 'pipeline' are the same term. Scoring
    that as a miss deflates coverage, and coverage is what the §6 gate refuses
    to write a resume on."""

    def test_plural_term_matches_singular_text(self):
        assert kc.contains("Built an ETL pipeline and a metrics dashboard", "pipelines")
        assert kc.contains("Built an ETL pipeline and a metrics dashboard", "dashboards")

    def test_singular_term_matches_plural_text(self):
        assert kc.contains("Shipped across three platforms", "platform")

    def test_es_and_ies_plurals(self):
        assert kc.contains("Ran regression analyses on batches", "batch")
        assert kc.contains("Owned the deploy process", "processes")
        assert kc.contains("Built an internal library", "libraries")

    def test_only_the_head_noun_inflects(self):
        assert kc.contains("Maintained our data pipeline", "data pipelines")

    def test_plurals_do_not_defeat_whole_word_matching(self):
        assert not kc.contains("Pythonic code", "Python")
        assert not kc.contains("parsed node.json files", "Node.js")

    def test_non_alphabetic_terms_are_never_inflected(self):
        assert kc.contains("Built in C++ and C", "C++")
        assert not kc.contains("Wrote Cs and Ds", "C++")


class TestGateBand:
    """§6 decides on must_have coverage, not the all-buckets score. Banding on the
    overall score refuses resumes that cover what a JD REQUIRES but little of what
    it merely prefers — which is every honest resume against a long JD."""

    def test_gate_ignores_unmet_nice_to_haves(self):
        """Real case (job 1963): 71% of must-haves, 30% overall. The gate's own
        rationale is 'missing most of what the JD requires' — this is not that."""
        profile = {
            "must_have": ["Python", "SQL"],
            "nice_to_have": [f"unheld-skill-{i}" for i in range(20)],
        }
        coverage = kc.coverage_score("I use Python and SQL", profile)
        assert coverage["must_have_score"] == 1.0
        assert coverage["score"] < kc.MIN_COVERAGE     # dragged down by nice-to-haves
        assert kc.gate_band(coverage) == "good"        # ...but it meets every requirement

    def test_missing_the_requirements_still_fails(self):
        profile = {"must_have": ["Rust", "Kubernetes"], "nice_to_have": ["Python"]}
        coverage = kc.coverage_score("I use Python", profile)
        assert coverage["must_have_score"] == 0.0
        assert kc.gate_band(coverage) == "poor"

    def test_partial_requirements_land_in_the_low_band(self):
        profile = {"must_have": ["Python", "SQL", "Rust", "Go"]}
        coverage = kc.coverage_score("I use Python and SQL", profile)
        assert coverage["must_have_score"] == 0.5
        assert kc.gate_band(coverage) == "low"

    def test_a_jd_that_requires_nothing_cannot_fail_the_gate(self):
        """No must_haves is our own blind spot (unparseable JD), not the candidate's."""
        coverage = kc.coverage_score("anything", {"nice_to_have": ["Kubernetes"]})
        assert coverage["must_have_score"] == 1.0
        assert kc.gate_band(coverage) == "good"


class TestCoverageScore:
    def test_full_coverage(self):
        text = ("Python SQL machine learning Kubernetes "
                "Bachelor's degree in Computer Science")
        result = kc.coverage_score(text, PROFILE)
        assert result["score"] == 1.0
        assert result["missed"]["must_have"] == []

    def test_zero_coverage(self):
        result = kc.coverage_score("I sell shoes.", PROFILE)
        assert result["score"] == 0.0
        assert set(result["missed"]["must_have"]) == {"Python", "SQL"}

    def test_weighting_favours_must_haves(self):
        """must_have=3 vs nice_to_have=1: covering the must-haves matters more."""
        musts = kc.coverage_score("Python SQL", PROFILE)["score"]
        nice = kc.coverage_score("Kubernetes", PROFILE)["score"]
        assert musts > nice

    def test_weighted_max_is_the_sum_of_term_weights(self):
        # 2 must (3 each) + 1 important (2) + 1 nice (1) + 1 phrase (3) = 12
        assert kc.coverage_score("", PROFILE)["weighted_max"] == 12.0

    def test_synonym_earns_half_credit(self):
        """The resume says 'ML'; the JD says 'machine learning'. Real coverage,
        but an ATS matching literally would miss it — so, half."""
        literal = kc.coverage_score("machine learning", PROFILE)
        synonym = kc.coverage_score("ML models", PROFILE)
        assert literal["weighted_total"] == 2.0
        assert synonym["weighted_total"] == 1.0
        assert "machine learning" in synonym["matched"]["important"]
        assert "machine learning" in synonym["matched_via_synonym"]

    def test_empty_profile_is_not_scored_as_a_bad_fit(self):
        """An unfetchable JD is our blind spot, not the candidate's failing. It
        must not trip the gate into refusing to write a resume."""
        result = kc.coverage_score("anything", {"must_have": [], "important": [],
                                                "nice_to_have": [], "ats_phrases": [], "synonyms": {}})
        assert result["score"] == 1.0
        assert result["weighted_max"] == 0.0
        assert kc.band(result["score"]) == "good"


class TestBulletSelectionScore:
    def test_points_by_bucket(self):
        assert kc.raw_coverage_score("Python", PROFILE) == 3      # must_have
        assert kc.raw_coverage_score("machine learning", PROFILE) == 2  # important
        assert kc.raw_coverage_score("Kubernetes", PROFILE) == 1  # nice_to_have

    def test_synonym_match_scores_two(self):
        # "ML" is listed under synonyms['machine learning'] -> +2, and does not
        # also match the literal 'machine learning' term.
        assert kc.raw_coverage_score("Trained ML models", PROFILE) == 2

    def test_scores_accumulate(self):
        assert kc.raw_coverage_score("Python and SQL for machine learning", PROFILE) == 3 + 3 + 2

    def test_irrelevant_bullet_scores_zero(self):
        assert kc.raw_coverage_score("Managed a retail storefront.", PROFILE) == 0


@pytest.mark.parametrize("score,expected", [
    (1.0, "good"), (0.70, "good"), (0.699, "low"), (0.50, "low"), (0.499, "poor"), (0.0, "poor"),
])
def test_gate_bands(score, expected):
    assert kc.band(score) == expected
