"""Dropdown answering, against a saved snapshot of a react-select form (§16).

The governing rule is §12: never guess. A dropdown is answered only when
profile.yaml states a value AND that value exactly matches an offered option.
"""

from pathlib import Path

import pytest

from jobpilot.apply import dropdowns, standard_questions

FIXTURES = Path(__file__).parent / "fixtures"

PROFILE = {
    "application_answers": {
        "requires_sponsorship": "Yes",
        "open_to_relocation": "Yes",
        "authorized_to_work_us": None,
    },
    "eeo": {
        "gender": "Male",
        "hispanic_ethnicity": "No",
        "race_ethnicity": "Asian",
        "veteran_status": None,        # deliberately unset
        "disability_status": None,
    },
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
def form(page):
    page.goto((FIXTURES / "form_comboboxes.html").as_uri(), wait_until="load")
    return page


def _chosen(page, box_id):
    el = page.query_selector(f"#{box_id}")
    return el.evaluate(
        "e => e.closest('.select__value-container').querySelector('.select__single-value')?.textContent || ''"
    )


# --- label routing ---------------------------------------------------------

@pytest.mark.parametrize("label, key", [
    ("Do you require visa sponsorship?", "requires_sponsorship"),
    ("Will you now or will you in the future require employment visa sponsorship to work…", "requires_sponsorship"),
    ("Are you legally authorized to work in the United States?", "authorized_to_work_us"),
    ("Are you open to working in-person in one of our offices 25% of the time?", "open_to_in_person"),
    ("Are you open to relocation for this role?", "open_to_relocation"),
    ("Have you ever interviewed at Anthropic before?", "interviewed_before"),
    ("Have you interviewed for this role in the past 3 months?", "interviewed_recently"),
    ("AI Policy for Application", "ai_policy_understood"),
    ("Gender", "gender"),
    ("Are you Hispanic/Latino?", "hispanic_ethnicity"),
    ("Veteran Status", "veteran_status"),
    ("Disability Status", "disability_status"),
])
def test_rule_routing(label, key):
    rule = standard_questions.rule_for(label)
    assert rule is not None and rule.key == key


def test_sponsorship_question_is_not_mistaken_for_work_authorization():
    """Both mention working in a country. They are different questions."""
    rule = standard_questions.rule_for(
        "Will you now or will you in the future require employment visa sponsorship "
        "to work in the country in which the job you're applying for is located?")
    assert rule.key == "requires_sponsorship"


def test_unrecognized_question_has_no_rule():
    assert standard_questions.rule_for("What is your favourite programming language?") is None


# --- option matching -------------------------------------------------------

def test_match_option_is_exact_after_normalizing():
    assert standard_questions.match_option("Decline to self identify",
                                           ["Male", "Female", "Decline To Self Identify"]) == "Decline To Self Identify"
    assert standard_questions.match_option("I don't wish to answer",
                                           ["I dont wish to answer"]) == "I dont wish to answer"


def test_match_option_refuses_a_near_miss():
    """'Yes' must never be substituted for 'Yes, I have a disability…'."""
    options = ["Yes, I have a disability, or have had one in the past",
               "No, I do not have a disability and have not had one in the past",
               "I do not want to answer"]
    assert standard_questions.match_option("Yes", options) is None


# --- driving the widget ----------------------------------------------------

def test_fills_the_questions_it_has_answers_for(form):
    report = dropdowns.fill_all(form, PROFILE)

    assert _chosen(form, "q_visa") == "Yes"
    assert _chosen(form, "q_relo") == "Yes"
    assert _chosen(form, "gender") == "Male"
    assert any("Do you require visa sponsorship" in a for a in report.answered)


def test_leaves_unset_eeo_fields_blank_and_reports_them(form):
    """veteran_status is null in the profile — JobPilot must not choose for you."""
    report = dropdowns.fill_all(form, PROFILE)

    assert _chosen(form, "veteran_status") == ""
    assert any("Veteran Status" in s and "eeo.veteran_status" in s for s in report.skipped)


def test_leaves_unrecognized_questions_blank_and_reports_them(form):
    report = dropdowns.fill_all(form, PROFILE)
    assert _chosen(form, "q_unknown") == ""
    assert any("favourite programming language" in s and "unrecognized" in s for s in report.skipped)


def test_reports_when_no_option_matches_the_configured_value(form):
    profile = {"application_answers": {"requires_sponsorship": "Maybe"}, "eeo": {}}
    report = dropdowns.fill_all(form, profile)

    assert _chosen(form, "q_visa") == ""
    assert any("no option matching 'Maybe'" in s for s in report.skipped)


def test_does_not_touch_a_dropdown_the_human_already_answered(form):
    form.click("#gender")
    form.wait_for_timeout(150)
    form.click("text=Female")          # the human chose
    form.wait_for_timeout(150)

    dropdowns.fill_all(form, PROFILE)
    assert _chosen(form, "gender") == "Female"   # not overwritten with "Male"


def test_answers_a_field_that_only_appears_after_another_is_answered(form):
    """Greenhouse hides 'Please identify your race' until Hispanic/Latino is answered."""
    assert form.query_selector("#race") is None

    report = dropdowns.fill_all(form, PROFILE)

    assert _chosen(form, "hispanic_ethnicity") == "No"
    assert _chosen(form, "race") == "Asian"
    assert any("identify your race" in a and "Asian" in a for a in report.answered)


def test_rescan_stops_once_nothing_new_is_answered(form):
    """A pass that answers nothing cannot reveal anything, so we stop."""
    report = dropdowns.fill_all(form, {"application_answers": {}, "eeo": {}})
    assert report.answered == []
    assert form.query_selector("#race") is None


def test_empty_profile_fills_nothing(form):
    report = dropdowns.fill_all(form, {})
    assert report.answered == []
    assert _chosen(form, "q_visa") == ""
