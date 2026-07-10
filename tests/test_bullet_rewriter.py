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
