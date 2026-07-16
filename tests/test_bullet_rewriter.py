from jobpilot.llm import ClaudeCLI
from jobpilot.tailor.bullet_rewriter import extract_bullet, rewrite_bullet

ORIGINAL = "Built a Python service that cut invoice processing time by 40% for 12 clients"
GOOD = "Cut invoice processing time 40% for 12 clients with a Python service"


def test_extract_plain_line():
    assert extract_bullet(GOOD, ORIGINAL) == GOOD


def test_extract_strips_preamble():
    raw = f"Here is the rewritten bullet:\n\n{GOOD}"
    assert extract_bullet(raw, ORIGINAL) == GOOD


def test_extract_strips_code_fence_and_quotes():
    assert extract_bullet(f'```\n"{GOOD}"\n```', ORIGINAL) == GOOD


def test_extract_strips_leading_bullet_char():
    assert extract_bullet(f"- {GOOD}", ORIGINAL) == GOOD
    assert extract_bullet(f"• {GOOD}", ORIGINAL) == GOOD


def test_extract_picks_line_closest_to_original_length():
    """A chatty answer: explanation lines plus the real bullet."""
    raw = (
        "I emphasized the impact metric first because the JD stresses ownership "
        "and measurable outcomes across the platform team and their services.\n"
        f"{GOOD}\n"
        "Let me know if you want another variation."
    )
    assert extract_bullet(raw, ORIGINAL) == GOOD


def test_extract_empty_returns_empty():
    assert extract_bullet("   \n\n ", ORIGINAL) == ""


def test_chatty_response_now_survives_quality_check():
    """Regression: a preamble used to trip the fabrication + length checks."""
    cli = ClaudeCLI(runner=lambda p, t: f"Here's the rewritten bullet:\n\n{GOOD}")
    result = rewrite_bullet({"id": "b1", "text": ORIGINAL}, "summary", cli)
    assert result.rewritten
    assert result.final == GOOD


def test_genuinely_fabricating_response_is_still_rejected():
    lie = "Built a Kubernetes and Terraform platform cutting invoice time 40% for 12 clients"
    cli = ClaudeCLI(runner=lambda p, t: lie)
    result = rewrite_bullet({"id": "b1", "text": ORIGINAL}, "summary", cli)
    assert not result.rewritten
    assert result.final == ORIGINAL
    assert any("kubernetes" in r for r in result.reasons)


# --- Keyword-aware rewriting (KEYWORD_TAILORING_SPEC §3) ---------------------

KEYWORDS = {
    "must_have": ["Kubernetes", "Python", "machine learning"],
    "important": ["Terraform"],
    "nice_to_have": [],
    "ats_phrases": [],
    "synonyms": {"machine learning": ["ML"]},
}


def test_keyword_context_reaches_the_prompt():
    seen = {}

    def runner(prompt, tier):
        seen["prompt"] = prompt
        return ORIGINAL

    rewrite_bullet({"id": "b1", "text": ORIGINAL}, "summary", ClaudeCLI(runner=runner),
                   keywords=KEYWORDS)
    assert "Kubernetes" in seen["prompt"]          # the must-have list is passed
    assert "genuinely present" in seen["prompt"]   # ...along with the rule that governs it


def test_keyword_on_the_jd_list_is_not_a_licence_to_add_it():
    """THE fabrication injection test (spec exit criteria).

    'Kubernetes' is a JD must-have and is handed to the rewriter in context. The
    model takes the bait and inserts it. quality_check must still reject the
    rewrite, and the ORIGINAL bullet must survive to the docx.
    """
    baited = "Built a Kubernetes-based Python service cutting invoice time 40% for 12 clients"
    cli = ClaudeCLI(runner=lambda p, t: baited)

    result = rewrite_bullet({"id": "b1", "text": ORIGINAL}, "summary", cli, keywords=KEYWORDS)

    assert not result.rewritten
    assert result.final == ORIGINAL
    assert "Kubernetes" not in result.final
    assert any("kubernetes" in r for r in result.reasons)


def test_a_truthful_synonym_substitution_is_allowed_through():
    """The flip side: the bullet already says what the JD wants, in other words.
    Swapping to the JD's phrasing adds no new fact, so the gate lets it pass."""
    original = "Built models to forecast demand for 12 clients"
    rewritten = "Built machine learning models forecasting demand for 12 clients"
    cli = ClaudeCLI(runner=lambda p, t: rewritten)

    result = rewrite_bullet({"id": "b1", "text": original}, "summary", cli, keywords=KEYWORDS)
    assert result.rewritten
    assert result.final == rewritten
