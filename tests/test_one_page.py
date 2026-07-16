"""The one-page budget (KEYWORD_TAILORING_SPEC §2.5).

A resume that spills onto a second page is a resume whose second page nobody
reads. These tests pin the trimming *policy*; the height model itself is checked
against Word's real pagination in scripts/check_page_count.py.
"""

from __future__ import annotations

import json
from pathlib import Path

from jobpilot.tailor import resume_builder as rb

BASE = json.loads((Path(__file__).parents[1] / "data" / "resume_base.json").read_text(encoding="utf-8"))


def resume_with(bullets_per_entry: int, text: str = "Did a thing with Python and SQL for clients.") -> dict:
    return {
        "header": {"name": "Test", "contact_line": "test@example.com"},
        "experience": [
            {"company": f"Co{i}", "title": "Analyst", "dates": "2025",
             "bullets": [{"id": f"c{i}-{j}", "text": text} for j in range(bullets_per_entry)]}
            for i in range(4)
        ],
        "skills": {},
    }


def test_the_real_base_resume_fits_on_one_page_after_trimming():
    """The 24-bullet base resume is two pages in Word. After trimming it is one —
    verified against Word's own pagination, not just this model."""
    trimmed, dropped = rb.fit_to_one_page(BASE, {})
    assert rb.fits_one_page(trimmed)
    assert dropped
    # Every job the candidate held is still on the page.
    assert len(trimmed["experience"]) == len(BASE["experience"])
    for entry in trimmed["experience"]:
        assert entry["bullets"]


def test_a_resume_that_already_fits_is_left_alone():
    small = resume_with(1)
    trimmed, dropped = rb.fit_to_one_page(small, {})
    assert dropped == []
    assert trimmed == small


def test_overlong_resume_is_trimmed_until_it_fits():
    fat = resume_with(12)
    assert not rb.fits_one_page(fat)
    trimmed, dropped = rb.fit_to_one_page(fat, {})
    assert rb.fits_one_page(trimmed)
    assert dropped


def test_the_lead_bullet_of_every_entry_survives():
    """§2.4: the resume must still say what the candidate did, not merely what
    the ATS wants to read."""
    fat = resume_with(12)
    trimmed, _ = rb.fit_to_one_page(fat, {})
    for entry in trimmed["experience"]:
        assert len(entry["bullets"]) >= 1
    # And it's the original lead bullet, not whatever survived.
    assert trimmed["experience"][0]["bullets"][0]["id"] == "c0-0"


def test_the_weakest_keyword_bullets_are_dropped_first():
    fat = resume_with(12)
    # Give one bullet per entry a high keyword score; it must outlive its siblings.
    ranks = {f"c{i}-3": 99 for i in range(4)}
    trimmed, dropped = rb.fit_to_one_page(fat, ranks)

    assert rb.fits_one_page(trimmed)
    assert dropped
    for i in range(4):
        surviving = {b["id"] for b in trimmed["experience"][i]["bullets"]}
        assert f"c{i}-3" in surviving, "a high-keyword bullet was dropped before a low one"


def test_trimming_does_not_mutate_the_input():
    fat = resume_with(12)
    before = json.dumps(fat, sort_keys=True)
    rb.fit_to_one_page(fat, {})
    assert json.dumps(fat, sort_keys=True) == before


def test_height_grows_with_content():
    assert rb.estimate_height_pt(resume_with(6)) > rb.estimate_height_pt(resume_with(2))


def test_long_bullets_wrap_to_more_lines():
    short = resume_with(2, "Short bullet.")
    long = resume_with(2, "A considerably longer bullet " * 12)
    assert rb.estimate_height_pt(long) > rb.estimate_height_pt(short)
