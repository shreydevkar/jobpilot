"""Prefill tests run against saved HTML snapshots — never live application forms
(PLAN.md §16). Playwright runs headless HERE because no human is applying; the
`apply` command itself refuses headless (see test_session_refuses_headless)."""

from pathlib import Path

import pytest

from jobpilot.apply import ats_detector, pipeline
from jobpilot.apply.form_fillers import get_filler
from jobpilot.apply.form_fillers.ashby import AshbyFiller
from jobpilot.apply.form_fillers.greenhouse import GreenhouseFiller
from jobpilot.apply.form_fillers.lever import LeverFiller
from jobpilot.apply.session import HeadlessRefused, browser_page

FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = {
    "name": "Test Candidate",
    "email": "test@example.edu",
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
    path = tmp_path_factory.mktemp("resumes") / "resume.docx"
    path.write_bytes(b"PK\x03\x04 fake docx")
    return path


def load(page, name: str) -> None:
    page.goto((FIXTURES / name).as_uri())


# --- ATS detection -----------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://job-boards.greenhouse.io/acme/jobs/123", ats_detector.GREENHOUSE),
    ("https://boards.greenhouse.io/acme/jobs/123", ats_detector.GREENHOUSE),
    ("https://jobs.lever.co/globex/abc-123", ats_detector.LEVER),
    ("https://jobs.ashbyhq.com/hooli/xyz", ats_detector.ASHBY),
    ("https://acme.wd1.myworkdayjobs.com/careers/job/123", ats_detector.WORKDAY),
    ("https://tesla.com/careers/search/job/123", ats_detector.UNKNOWN),
    # Greenhouse embedded on a company's own careers site — gh_jid is the tell.
    ("https://www.akunacapital.com/careers/job/8035515/?gh_jid=8035515", ats_detector.GREENHOUSE),
    ("https://www.brex.com/careers/8490327002?gh_jid=8490327002", ats_detector.GREENHOUSE),
])
def test_detect(url, expected):
    assert ats_detector.detect(url) == expected


def test_workday_is_detected_but_not_supported_yet():
    url = "https://acme.wd1.myworkdayjobs.com/careers/job/1"
    assert ats_detector.detect(url) == ats_detector.WORKDAY
    assert not ats_detector.is_supported(url)
    assert get_filler(url) is None


def test_get_filler_picks_the_right_class():
    assert isinstance(get_filler("https://job-boards.greenhouse.io/a/jobs/1"), GreenhouseFiller)
    assert isinstance(get_filler("https://jobs.lever.co/a/b"), LeverFiller)
    assert isinstance(get_filler("https://jobs.ashbyhq.com/a/b"), AshbyFiller)


# --- Safety ------------------------------------------------------------------

def test_session_refuses_headless():
    """§19: headless browsing for `apply` is refused at the API level."""
    with pytest.raises(HeadlessRefused, match="headed"):
        with browser_page(headless=True):
            pass


def test_prefill_never_submits_the_form(page, resume):
    """The single most important test in this file."""
    load(page, "form_greenhouse.html")
    GreenhouseFiller().fill(page, PROFILE, resume, "Dear Hiring Manager,\n\nHello.")
    assert page.evaluate("window.__submitted") is None


def test_unrecognized_required_question_is_left_blank_and_reported(page, resume):
    """The visa question is exactly the kind of field a wrong guess would ruin."""
    load(page, "form_greenhouse.html")
    report = GreenhouseFiller().fill(page, PROFILE, resume)
    assert page.eval_on_selector("#q_visa", "el => el.value") == ""
    assert any("visa" in s for s in report.skipped)


# --- Greenhouse --------------------------------------------------------------

def test_greenhouse_fills_known_fields(page, resume):
    load(page, "form_greenhouse.html")
    report = GreenhouseFiller().fill(page, PROFILE, resume, "Dear Hiring Manager,\n\nHello.")

    assert page.eval_on_selector("#first_name", "el => el.value") == "Test"
    assert page.eval_on_selector("#last_name", "el => el.value") == "Candidate"
    assert page.eval_on_selector("#email", "el => el.value") == "test@example.edu"
    assert page.eval_on_selector("#phone", "el => el.value") == "+1-555-555-0123"
    assert "Dear Hiring Manager" in page.eval_on_selector("#cover_letter_text", "el => el.value")
    assert page.eval_on_selector("#linkedin_url", "el => el.value").startswith("https://")

    assert "resume" in report.uploaded
    assert {"first_name", "last_name", "email", "phone"} <= set(report.filled)


def test_greenhouse_uploads_the_resume(page, resume):
    load(page, "form_greenhouse.html")
    GreenhouseFiller().fill(page, PROFILE, resume)
    assert page.eval_on_selector("#resume", "el => el.files.length") == 1
    assert page.eval_on_selector("#resume", "el => el.files[0].name") == "resume.docx"


# --- Lever / Ashby -----------------------------------------------------------

def test_lever_uses_single_name_field(page, resume):
    load(page, "form_lever.html")
    report = LeverFiller().fill(page, PROFILE, resume, "Hello.")
    assert page.eval_on_selector("input[name='name']", "el => el.value") == "Test Candidate"
    assert page.eval_on_selector("input[name='urls[LinkedIn]']", "el => el.value").startswith("https://")
    assert page.evaluate("window.__submitted") is None
    assert "resume" in report.uploaded


def test_ashby_fills_systemfields(page, resume):
    load(page, "form_ashby.html")
    report = AshbyFiller().fill(page, PROFILE, resume, "Hello.")
    assert page.eval_on_selector("input[name='_systemfield_name']", "el => el.value") == "Test Candidate"
    assert page.eval_on_selector("input[name='_systemfield_email']", "el => el.value") == "test@example.edu"
    assert page.evaluate("window.__submitted") is None
    assert "resume" in report.uploaded


def test_missing_profile_value_is_reported_not_guessed(page, resume):
    load(page, "form_greenhouse.html")
    report = GreenhouseFiller().fill(page, {**PROFILE, "phone": ""}, resume)
    assert page.eval_on_selector("#phone", "el => el.value") == ""
    assert any("phone" in s and "profile.yaml" in s for s in report.skipped)


# --- Preconditions -----------------------------------------------------------

def test_prepare_rejects_untailored_job(conn):
    conn.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at) "
                 "VALUES (1,'greenhouse','x','Acme','SWE','https://job-boards.greenhouse.io/a/jobs/1','2026-07-01')")
    conn.commit()
    with pytest.raises(pipeline.ApplyError, match="no tailored resume"):
        pipeline.prepare(conn, 1)


def test_prepare_rejects_unsupported_ats(conn):
    conn.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at) "
                 "VALUES (1,'x','x','Acme','SWE','https://acme.wd1.myworkdayjobs.com/j/1','2026-07-01')")
    conn.commit()
    with pytest.raises(pipeline.ApplyError, match="unsupported ATS"):
        pipeline.prepare(conn, 1)


def test_prepare_rejects_missing_resume_file(conn, tmp_path):
    conn.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at) "
                 "VALUES (1,'greenhouse','x','Acme','SWE','https://job-boards.greenhouse.io/a/jobs/1','2026-07-01')")
    conn.execute("INSERT INTO applications (job_id, status, resume_path, last_updated) "
                 "VALUES (1,'tailored',?, '2026-07-01')", (str(tmp_path / "gone.docx"),))
    conn.commit()
    with pytest.raises(pipeline.ApplyError, match="missing from disk"):
        pipeline.prepare(conn, 1)


def test_prepare_succeeds_and_loads_cover_letter(conn, tmp_path):
    resume = tmp_path / "r.docx"
    resume.write_bytes(b"x")
    cl = tmp_path / "cl.txt"
    cl.write_text("Dear Hiring Manager,", encoding="utf-8")

    conn.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at) "
                 "VALUES (1,'greenhouse','x','Acme','SWE','https://job-boards.greenhouse.io/a/jobs/1','2026-07-01')")
    conn.execute("INSERT INTO applications (job_id, status, resume_path, cover_letter_path, last_updated) "
                 "VALUES (1,'tailored',?,?, '2026-07-01')", (str(resume), str(cl)))
    conn.commit()

    ctx = pipeline.prepare(conn, 1)
    assert ctx.ats == "greenhouse"
    assert ctx.cover_letter.startswith("Dear Hiring Manager")


def test_status_transitions(conn, tmp_path):
    resume = tmp_path / "r.docx"
    resume.write_bytes(b"x")
    conn.execute("INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at) "
                 "VALUES (1,'greenhouse','x','Acme','SWE','https://job-boards.greenhouse.io/a/jobs/1','2026-07-01')")
    conn.execute("INSERT INTO applications (job_id, status, resume_path, last_updated) "
                 "VALUES (1,'tailored',?, '2026-07-01')", (str(resume),))
    conn.commit()

    pipeline.mark_prefilled(conn, 1)
    assert conn.execute("SELECT status FROM applications WHERE job_id=1").fetchone()[0] == "prefilled"

    pipeline.mark_submitted(conn, 1)
    row = conn.execute("SELECT status, submitted_at FROM applications WHERE job_id=1").fetchone()
    assert row["status"] == "submitted" and row["submitted_at"]
