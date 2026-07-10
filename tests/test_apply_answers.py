"""Open-ended answers, driven against a saved HTML snapshot (§16) — never a live form."""

from pathlib import Path

import pytest

from jobpilot.apply import pipeline, questions
from jobpilot.apply.form_fillers.base import FillReport
from jobpilot.tailor import answers

FIXTURES = Path(__file__).parent / "fixtures"

JOB = {"id": 1, "company": "Anthropic", "title": "Data Scientist, GTM",
       "description": "Python and SQL. Causal inference.", "url": "https://job-boards.greenhouse.io/a/jobs/1"}

RESUME = {
    "header": {"name": "Test Candidate"},
    "experience": [{"company": "Centrum", "title": "Analyst", "dates": "Jul 2025 - Aug 2025",
                    "bullets": [{"text": "Built a 20-year financial model using Python."}]}],
    "skills": {"languages": {"strong": ["Python"]}},
}

VOICE = {"motivations": ["I build determinism layers because the number has to be real."]}


@pytest.fixture(scope="module")
def page():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        pg = browser.new_page()
        yield pg
        browser.close()


@pytest.fixture
def form(page):
    page.goto((FIXTURES / "form_greenhouse_questions.html").as_uri())
    return page


GROUNDED = "I build determinism layers because the number has to be real."
GROUNDED_OTHER = "At Centrum I built a 20-year financial model with Python, and it held up."


class BatchCLI:
    """Serves `texts` for a batched call, and falls back to single-question `ask`.

    Fewer texts than questions means the batch under-answers, exercising the
    per-question fallback path.
    """

    def __init__(self, *texts):
        self.texts = list(texts) or [GROUNDED, GROUNDED_OTHER]
        self.json_calls = 0
        self.text_calls = 0

    def ask(self, prompt, tier="fast"):
        self.text_calls += 1
        return self.texts[min(self.text_calls - 1, len(self.texts) - 1)]

    def ask_json(self, prompt, tier="fast"):
        self.json_calls += 1
        return [{"index": i, "text": t} for i, t in enumerate(self.texts)]


def _ctx(saved=None, company=None):
    return pipeline.PrefillContext(
        job=JOB, resume_path=Path("x.docx"), cover_letter=None, ats="greenhouse",
        resume=RESUME, voice=VOICE, answers=saved or {}, company_answers=company or {},
    )


# --- question discovery ----------------------------------------------------

def test_extract_finds_open_ended_questions(form):
    found = [q.text for q in questions.extract(form)]
    assert any("Why Anthropic?" in q for q in found)
    assert any("proud of" in q for q in found)          # aria-label path


def test_extract_skips_the_cover_letter_box(form):
    assert not any("cover letter" in q.text.lower() for q in questions.extract(form))


def test_extract_skips_labels_too_short_to_be_questions(form):
    assert not any(q.text.strip() == "Notes" for q in questions.extract(form))


def test_extract_skips_the_additional_information_catch_all(form):
    """Not a question. Filling it produced a near-duplicate of the real essay."""
    assert not any("additional information" in q.text.lower() for q in questions.extract(form))


def test_extract_picks_up_the_word_count_hint_from_the_description(form):
    """Greenhouse puts '200-400 words' in a description element, not the label."""
    why = next(q for q in questions.extract(form) if q.text.startswith("Why Anthropic?"))
    assert "200-400 words" in why.text
    assert answers.word_target(why.text) == (200, 400)


@pytest.mark.parametrize("label, expected", [
    ("Why do you want to work here?", True),
    ("Tell us about something you built.", True),
    ("Describe a hard technical problem.", True),
    ("In your own words, what motivates you", True),
    ("Additional Information", False),
    ("Additional information (optional)", False),
    ("Anything else we should know", False),
    ("Comments", False),
    ("Other information", False),
    ("Notes", False),
    ("Employment history details", False),   # long enough, but asks nothing
])
def test_is_open_ended_question(label, expected):
    assert questions.is_open_ended_question(label) is expected


def test_extract_skips_boxes_that_already_have_text(form):
    form.fill("#question_why", "already answered")
    assert not any("Why Anthropic?" in q.text for q in questions.extract(form))


# --- filling ---------------------------------------------------------------

def test_answers_are_drafted_and_filled(form):
    report = FillReport(ats="greenhouse")
    cli = BatchCLI(GROUNDED, GROUNDED_OTHER)
    filled, drafted = pipeline.answer_open_questions(form, _ctx(), report, cli=cli)

    assert len(drafted) == 2 and len(filled) == 2   # cover letter box excluded
    assert form.input_value("#question_why").startswith("I build determinism layers")
    assert all("[drafted]" in a for a in report.answered)


def test_no_cli_means_questions_are_left_blank(form):
    """§12: never guess. Without a model, the human fills it in."""
    report = FillReport(ats="greenhouse")
    filled, drafted = pipeline.answer_open_questions(form, _ctx(), report, cli=None)

    assert (filled, drafted) == ([], [])
    assert form.input_value("#question_why") == ""


def test_a_saved_answer_wins_over_the_model(form):
    """The .md file is where the user's edits live. It must not be regenerated."""
    label = next(q.text for q in questions.extract(form) if "Why Anthropic?" in q.text)
    saved = {answers.normalize_question(label): "My own words, edited by hand."}

    report = FillReport(ats="greenhouse")
    cli = BatchCLI(GROUNDED_OTHER)
    filled, drafted = pipeline.answer_open_questions(form, _ctx(saved), report, cli=cli)

    assert form.input_value("#question_why") == "My own words, edited by hand."
    assert cli.text_calls == 1               # one question left; the simple prompt handles it
    assert len(drafted) == 1
    assert any("[your saved answer]" in a for a in report.answered)


def test_unverified_claims_reach_the_form_text_and_the_report(form):
    """An unverifiable claim is prefilled WITH its marker, so it cannot be submitted unseen."""
    report = FillReport(ats="greenhouse")
    cli = BatchCLI("I deployed Kubernetes clusters at Goldman Sachs for many years running.",
                   GROUNDED_OTHER)
    pipeline.answer_open_questions(form, _ctx(), report, cli=cli)

    assert report.unverified
    assert answers.MARKER in form.input_value("#question_why")
    assert report.needs_attention


def test_a_duplicated_answer_is_left_blank_not_pasted_twice(form):
    """Both questions draw on the same voice.yaml, so a lazy model returns one essay."""
    report = FillReport(ats="greenhouse")
    filled, drafted = pipeline.answer_open_questions(form, _ctx(), report, cli=BatchCLI(GROUNDED))

    assert len(filled) == 1                                  # the second was suppressed
    assert form.input_value("#question_proud") == ""
    assert any("duplicated an earlier one" in s for s in report.skipped)


def test_distinct_answers_both_get_filled(form):
    report = FillReport(ats="greenhouse")
    filled, _ = pipeline.answer_open_questions(form, _ctx(), report, cli=BatchCLI(GROUNDED, GROUNDED_OTHER))
    assert len(filled) == 2
    assert form.input_value("#question_proud").startswith("At Centrum")


def test_two_questions_cost_one_cli_call(form):
    """The speed fix: batched, not one ~35s call per question."""
    report = FillReport(ats="greenhouse")
    cli = BatchCLI(GROUNDED, GROUNDED_OTHER)
    filled, drafted = pipeline.answer_open_questions(form, _ctx(), report, cli=cli)

    assert cli.json_calls == 1
    assert cli.text_calls == 0
    assert len(filled) == 2


def test_company_answer_is_reused_with_no_cli_call(form):
    """'Why Anthropic?' is a company question — the second role must be free."""
    label = next(q.text for q in questions.extract(form) if q.text.startswith("Why Anthropic?"))
    company = {answers.normalize_question(label): "Reused company answer, written once."}

    report = FillReport(ats="greenhouse")
    cli = BatchCLI(GROUNDED_OTHER)
    filled, drafted = pipeline.answer_open_questions(form, _ctx(company=company), report, cli=cli)

    assert form.input_value("#question_why") == "Reused company answer, written once."
    assert len(drafted) == 1                       # only the role-specific question was drafted
    assert any("reused from Anthropic" in a for a in report.answered)


def test_job_specific_answer_beats_the_company_answer(form):
    label = next(q.text for q in questions.extract(form) if q.text.startswith("Why Anthropic?"))
    key = answers.normalize_question(label)

    report = FillReport(ats="greenhouse")
    pipeline.answer_open_questions(
        form, _ctx(saved={key: "Job-specific."}, company={key: "Company-level."}),
        report, cli=BatchCLI(GROUNDED_OTHER))
    assert form.input_value("#question_why") == "Job-specific."


def test_missing_voice_file_reports_instead_of_inventing(form):
    report = FillReport(ats="greenhouse")
    ctx = pipeline.PrefillContext(job=JOB, resume_path=Path("x.docx"), cover_letter=None,
                                  ats="greenhouse", resume=RESUME, voice={}, answers={})
    filled, drafted = pipeline.answer_open_questions(form, ctx, report, cli=BatchCLI())

    assert (filled, drafted) == ([], [])
    assert any("voice.yaml" in s for s in report.skipped)
    assert form.input_value("#question_why") == ""
