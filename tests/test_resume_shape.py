"""A real resume nests skills (strong/working) and carries a leadership section.
These tests pin both shapes so a refactor can't silently drop a section or start
matching group names as skills.

The fixture mirrors the real data/resume_base.json, which is gitignored (PII).
"""

import json
from pathlib import Path

import pytest
from docx import Document

from conftest import echo_bullets, fast_cli

from jobpilot.score import fit_scorer
from jobpilot.tailor import bullet_rewriter, resume_builder, strength_score
from jobpilot.tailor.quality_check import check_placeholders
from jobpilot.textutil import flatten_skills

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
REAL_RESUME = json.loads((FIXTURES / "resume_full_shape.json").read_text(encoding="utf-8"))

JOB = {"id": 1, "title": "Software Engineer, New Grad", "company": "Acme",
       "description": "Python and SQL.", "sponsorship_status": "sponsors"}


def test_flatten_skills_collects_leaves_not_group_names():
    nested = {"languages": {"strong": ["Python"], "working": ["C++"]},
              "domains": {"strong": ["project finance"]}}
    flat = flatten_skills(nested)
    assert set(flat) == {"Python", "C++", "project finance"}
    assert "strong" not in flat and "working" not in flat


def test_flatten_skills_handles_flat_lists_and_empties():
    assert flatten_skills({"languages": ["Python"]}) == ["Python"]
    assert flatten_skills({}) == []
    assert flatten_skills(None) == []


def test_fit_scorer_reads_nested_profile_skills():
    profile = {"skills": {"languages": {"strong": ["Python"]}}}
    tiers = {"fallback_tier": 0.15, "locations": {}}
    reqs = {"must_have": [{"text": "Proficiency in Python", "category": "skill"}],
            "nice_to_have": [], "disqualifiers": []}
    weights = {"swe": {"skill_match": 1.0}}
    fit, reasoning = fit_scorer.score_job({**JOB, "track": "swe", "remote": 0, "location": None},
                                          reqs, profile, weights, tiers)
    assert fit == 100.0  # would be 0 if 'strong' were treated as the skill


def test_fixture_has_no_placeholders_left():
    assert check_placeholders(REAL_RESUME).ok


@pytest.mark.skipif(
    not (PROJECT_ROOT / "data" / "resume_base.json").exists(),
    reason="resume_base.json is gitignored; only present on the owner's machine",
)
def test_local_resume_is_filled_in_and_buildable(tmp_path):
    resume = json.loads((PROJECT_ROOT / "data" / "resume_base.json").read_text(encoding="utf-8"))
    assert check_placeholders(resume).ok, "fill in the TODO: markers"
    resume_builder.build(resume, JOB, out_path=tmp_path / "r.docx")


def test_real_resume_builds_with_all_sections(tmp_path):
    out = resume_builder.build(REAL_RESUME, JOB, out_path=tmp_path / "r.docx")
    text = "\n".join(p.text for p in Document(out).paragraphs)

    for section in ("EDUCATION", "EXPERIENCE", "PROJECTS", "LEADERSHIP & AWARDS", "SKILLS"):
        assert section in text, section
    assert "Boston University" in text
    assert "Centrum India" in text and "Jainam Broking Limited" in text
    assert "GridOS" in text and "Wanderly" in text
    assert "Quant Club UB" in text          # leadership survived
    assert "Aarati Community" in text
    assert len(Document(out).tables) == 0   # ATS parseability


def test_skills_render_flattened_not_as_group_names(tmp_path):
    out = resume_builder.build(REAL_RESUME, JOB, out_path=tmp_path / "r.docx")
    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "Python, Java, SQL" in text
    assert "Languages: strong" not in text


def test_to_text_includes_leadership_and_flat_skills():
    text = resume_builder.to_text(REAL_RESUME)
    assert "Quant Club UB" in text
    assert "XGBoost" in text
    assert "Domains: project finance" in text


def test_strength_score_counts_leadership_bullets():
    """quantification and parseability must see all 3 bullet sections."""
    with_leadership = strength_score.quantification(REAL_RESUME)
    stripped = {**REAL_RESUME, "leadership": []}
    assert with_leadership != strength_score.quantification(stripped)


@pytest.mark.parametrize("batch", [True, False])
def test_tailor_covers_leadership_section(batch):
    """Every bullet in all three sections gets a rewrite attempt, batched or not."""
    # 20 bullets > the 10/min throttle, so use a fake clock or this really sleeps.
    _, results, _ = bullet_rewriter.tailor_resume(
        REAL_RESUME, JOB,
        {"must_have": [], "nice_to_have": [], "disqualifiers": []},
        fast_cli(echo_bullets),
        batch=batch,
    )
    ids = {r.bullet_id for r in results}
    assert "centrum-1" in ids and "gridos-1" in ids
    assert "quantclub-1" in ids and "aarati-1" in ids   # leadership was skipped before
    assert all(r.rewritten for r in results)            # echo must pass the quality gate


def test_dashboard_settings_page_survives_nested_profile_skills():
    """profile.yaml's nested skills must not break anything that reads them."""
    from jobpilot.config import load_profile

    profile = load_profile()
    flat = flatten_skills(profile.get("skills", {}))
    assert flat, "profile.yaml has no skills"
    assert "strong" not in flat and "working" not in flat
