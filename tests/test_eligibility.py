"""Knockouts must be applied by the fit ranking, not discovered later at
tailoring time. Otherwise the top of the job list is full of roles you cannot get."""

import pytest

from jobpilot import eligibility
from jobpilot.score import fit_scorer

F1 = {"visa": {"requires_sponsorship": True}, "skills": {"languages": ["Python"]}}
TIERS = {"fallback_tier": 0.15,
         "locations": {"San Francisco": {"default": 1.0, "aliases": ["San Francisco"]}}}
CITIZEN = {**F1, "visa": {"requires_sponsorship": False}}

JOB = {"title": "Data Scientist", "company": "Acme", "location": "San Francisco, CA",
       "remote": 0, "track": "ds", "sponsorship_status": "sponsors", "description": ""}

WEIGHTS = {"ds": {"skill_match": 0.40, "ml_project_relevance": 0.20, "sponsorship_match": 0.20,
                  "seniority_match": 0.10, "location_match": 0.10}}


def reqs(*must, years=None):
    return {"must_have": [{"text": t, "category": "education"} for t in must],
            "nice_to_have": [], "disqualifiers": [], "years_experience_required": years}


def test_no_knockouts_for_a_normal_new_grad_posting():
    assert eligibility.check(JOB, reqs("BS in Computer Science"), F1) == []


def test_phd_requirement_is_a_knockout():
    failures = eligibility.check(JOB, reqs("Ph.D. in molecular biology"), F1)
    assert any("advanced degree" in f for f in failures)


@pytest.mark.parametrize("text", [
    "PhD in Computer Science", "Ph.D. in physics", "Doctorate required",
    "Master's degree required",
])
def test_advanced_degree_variants(text):
    assert eligibility.check(JOB, reqs(text), F1)


@pytest.mark.parametrize("text", [
    "PhD or equivalent experience",
    "Ph.D. or relevant experience in ML",
    "PhD preferred",
    "Doctorate is a plus",
    "PhD nice to have",
])
def test_phd_with_an_escape_hatch_is_not_a_knockout(text):
    """'PhD or equivalent experience' is an invitation, not a wall."""
    assert eligibility.check(JOB, reqs(text), F1) == []


def test_years_of_experience_knockout():
    assert eligibility.check(JOB, reqs("5+ years of industry experience"), F1)
    assert eligibility.check(JOB, reqs("2+ years of experience"), F1) == []
    assert eligibility.check(JOB, reqs("Some experience", years=7), F1)


def test_work_authorization_knockout_only_applies_to_visa_holders():
    job = {**JOB, "sponsorship_status": "no_sponsorship"}
    assert eligibility.check(job, reqs("BS in CS"), F1)
    assert eligibility.check(job, reqs("BS in CS"), CITIZEN) == []


def test_citizenship_language_in_description_triggers_auth_knockout():
    job = {**JOB, "sponsorship_status": "unknown",
           "description": "Must be a US citizen with active security clearance."}
    assert eligibility.check(job, reqs("BS in CS"), F1)


def test_passing_mention_of_phd_in_the_description_does_not_knock_out():
    """Only stated requirements count. A JD that name-drops PhDs in its blurb
    about the team must not disqualify the role."""
    job = {**JOB, "description": "Our team includes PhDs from top labs. You will build things."}
    assert eligibility.check(job, reqs("BS in Computer Science"), F1) == []


# --- integration with the fit ranking ----------------------------------------

def test_fit_score_is_capped_by_a_knockout():
    clean, _ = fit_scorer.score_job(JOB, reqs("BS in Computer Science"), F1, WEIGHTS, TIERS)
    phd, reasoning = fit_scorer.score_job(JOB, reqs("Ph.D. in biology"), F1, WEIGHTS, TIERS)

    assert clean > eligibility.KNOCKOUT_CAP        # a good match ranks high
    assert phd <= eligibility.KNOCKOUT_CAP         # the PhD role cannot
    assert "KNOCKOUT" in reasoning and "advanced degree" in reasoning


def test_fit_and_strength_agree_about_eligibility():
    """The two scorers share one definition; a 96-fit job can't be a 40-strength one."""
    import json
    from pathlib import Path

    from jobpilot.tailor import strength_score

    resume = json.loads((Path(__file__).parent / "fixtures" / "resume_full_shape.json")
                        .read_text(encoding="utf-8"))
    phd_reqs = reqs("Ph.D. in molecular biology")

    fit, _ = fit_scorer.score_job(JOB, phd_reqs, F1, WEIGHTS, TIERS)
    strength = strength_score.compute(resume, {**JOB, "id": 1}, phd_reqs, F1)

    assert fit <= eligibility.KNOCKOUT_CAP
    assert strength.capped_by_knockout
