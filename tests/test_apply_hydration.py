"""A form that re-renders after we fill it.

Modelled on job-boards.greenhouse.io, measured 2026-07-09: inputs attach ~45ms
after domcontentloaded, React hydrates ~500ms later and discards every value
written before that. The old filler reported those writes as 'filled', so the
form reached the human looking complete while being empty.
"""

from pathlib import Path

import pytest

from jobpilot.apply.form_fillers.base import _same, _try_fill, _try_upload
from jobpilot.apply.form_fillers.greenhouse import GreenhouseFiller
from jobpilot.apply.pipeline import _await_form

FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = {
    "name": "Test Candidate",
    "email": "candidate@example.edu",
    "phone": "+1-555-555-0123",
    "location": "Boston, MA",
    "linkedin": "linkedin.com/in/test-candidate",
    "github": "github.com/test-candidate",
}


@pytest.fixture(scope="module")
def page():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        pg = browser.new_page()
        yield pg
        browser.close()


@pytest.fixture
def resume(tmp_path_factory):
    path = tmp_path_factory.mktemp("r") / "resume.docx"
    path.write_bytes(b"PK\x03\x04 fake docx")
    return path


def _open(page):
    page.goto((FIXTURES / "form_hydrating.html").as_uri(), wait_until="domcontentloaded")


# --- the comparison helper -------------------------------------------------

@pytest.mark.parametrize("actual, expected, ok", [
    ("Test", "Test", True),
    ("", "Test", False),
    ("   ", "Test", False),
    ("+15555550123", "+1-555-555-0123", True),   # widget stripped the dashes
    ("(555) 555-0123", "5555550123", True),
    ("Someone Else", "Test", False),
])
def test_same_ignores_reformatting_but_not_emptiness(actual, expected, ok):
    assert _same(actual, expected) is ok


# --- the bug ---------------------------------------------------------------

def test_fill_survives_a_late_rerender(page):
    """Fill immediately, before hydration. The retry must win."""
    _open(page)
    assert _try_fill(page, ("#first_name",), "Test") is True
    page.wait_for_timeout(600)                      # let hydration finish
    assert page.input_value("#first_name") == "Test"


def test_fill_reports_false_when_the_value_never_lands(page):
    """A field that exists but refuses the value must not be reported as filled."""
    _open(page)
    page.wait_for_timeout(500)
    page.eval_on_selector("#last_name", "e => e.setAttribute('readonly', 'readonly')")
    assert _try_fill(page, ("#last_name",), "Candidate") is False


def test_fill_returns_false_for_a_missing_field(page):
    _open(page)
    assert _try_fill(page, ("#nonexistent",), "x") is False


def test_upload_survives_the_input_being_replaced(page, resume):
    """Hydration swaps the file input for a fresh node, dropping our file."""
    _open(page)
    assert _try_upload(page, ("input#resume", "input[type='file']"), resume) is True
    page.wait_for_timeout(600)
    assert page.eval_on_selector("input#resume", "e => e.files.length") == 1


def test_await_form_waits_past_hydration(page):
    _open(page)
    _await_form(page)
    assert page.evaluate("window.__hydrated") is True


# --- end to end ------------------------------------------------------------

def test_greenhouse_filler_actually_fills_a_hydrating_form(page, resume):
    _open(page)
    _await_form(page)
    report = GreenhouseFiller().fill(page, PROFILE, resume, None, scan_unhandled=False)

    page.wait_for_timeout(600)
    assert page.input_value("#first_name") == "Test"
    assert page.input_value("#last_name") == "Candidate"
    assert page.input_value("#email") == "candidate@example.edu"
    assert page.eval_on_selector("input#resume", "e => e.files.length") == 1

    assert "first_name" in report.filled and "resume" in report.uploaded


def test_report_does_not_claim_fields_it_did_not_fill(page, resume):
    """The heart of it: `filled` must mean filled."""
    _open(page)
    _await_form(page)
    report = GreenhouseFiller().fill(page, PROFILE, resume, None, scan_unhandled=False)

    page.wait_for_timeout(600)
    for logical, selector in [("first_name", "#first_name"), ("last_name", "#last_name"),
                              ("email", "#email"), ("phone", "#phone")]:
        if logical in report.filled:
            assert page.input_value(selector).strip(), f"{logical} reported filled but is empty"
