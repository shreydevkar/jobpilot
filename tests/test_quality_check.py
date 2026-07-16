from jobpilot.tailor import quality_check as qc

ORIGINAL = "Built a Python service that cut invoice processing time by 40% for 12 clients"


def test_accepts_faithful_rephrase():
    rewritten = "Cut invoice processing time 40% for 12 clients by building a Python service"
    assert qc.check_bullet(ORIGINAL, rewritten).ok


def test_rejects_fabricated_skill():
    """The core safety property: the LLM cannot add a technology you never used."""
    rewritten = "Built a Python and Kubernetes service that cut invoice time by 40% for 12 clients"
    result = qc.check_bullet(ORIGINAL, rewritten)
    assert not result.ok
    assert any("kubernetes" in r for r in result.reasons)


def test_stated_skill_may_be_woven_in():
    """A term from the user's own skills section is an existing claim, not a
    fabrication — allowed_terms exempts it from the tech-token check."""
    rewritten = "Built a Python service on AWS that cut invoice processing time by 40% for 12 clients"
    assert not qc.check_bullet(ORIGINAL, rewritten).ok  # without the allowance: fabrication
    assert qc.check_bullet(ORIGINAL, rewritten, allowed_terms={"aws"}).ok


def test_stated_skill_tokens_flattens_the_skills_section():
    resume = {"skills": {"languages": {"strong": ["Python", "SQL"]},
                         "libraries": {"tools": ["AWS", "Excel"]}}}
    tokens = qc.stated_skill_tokens(resume)
    assert {"python", "sql", "aws", "excel"} <= tokens


def test_rejects_fabricated_metric():
    rewritten = "Built a Python service that cut invoice processing time by 90% for 12 clients"
    result = qc.check_bullet(ORIGINAL, rewritten)
    assert not result.ok
    assert any("fabricated metrics" in r for r in result.reasons)


def test_rejects_dropped_date():
    original = "Interned at Centrum in Jul 2025 building models"
    rewritten = "Interned at Centrum building financial models"
    result = qc.check_bullet(original, rewritten)
    assert not result.ok
    assert any("dropped dates" in r.lower() for r in result.reasons)


def test_month_prefixed_words_are_not_dates():
    """`market`, `decision`, `novel` etc. start with month abbreviations but are not dates.

    Rewording them away must not trip the date-preservation check.
    """
    for word, replacement in [
        ("market", "sector"),           # mar
        ("marketplace", "platform"),    # mar
        ("decision", "choice"),         # dec
        ("novel", "new"),               # nov
        ("augmented", "extended"),      # aug
        ("octopus", "network"),         # oct
        ("junior", "entry-level"),      # jun
        ("aprons", "uniforms"),         # apr
    ]:
        original = f"Drove {word} analysis for 12 clients using Python and SQL every week"
        rewritten = f"Drove {replacement} analysis for 12 clients using Python and SQL every week"
        result = qc.check_bullet(original, rewritten)
        assert result.ok, f"{word!r} misread as a date: {result.reasons}"


def test_real_months_are_still_dates():
    """The check must keep catching genuinely dropped months and years."""
    for month in ["Jul 2025", "July 2025", "Dec", "September", "Sept 2024", "May 2025"]:
        original = f"Shipped the pricing model in {month} for 12 enterprise clients"
        rewritten = "Shipped the pricing model for 12 enterprise clients overall"
        result = qc.check_bullet(original, rewritten)
        assert not result.ok, f"dropped {month!r} went undetected"
        assert any("dropped dates" in r.lower() for r in result.reasons)


def test_bare_may_is_a_verb_not_a_month():
    original = "Built forecasts that may reduce processing time by 40% for 12 clients"
    rewritten = "Built forecasts reducing processing time by 40% for 12 clients overall"
    assert qc.check_bullet(original, rewritten).ok


def test_date_comparison_ignores_whitespace_and_case():
    original = "Interned at Centrum in Jul 2025 building models for 12 clients"
    rewritten = "Interned at Centrum in JUL  2025 building financial models for clients"
    assert qc.check_bullet(original, rewritten).ok


def test_rejects_length_drift():
    assert not qc.check_bullet(ORIGINAL, "Built a Python service").ok           # too short
    long = ORIGINAL + " " + " ".join(["extra"] * 20)
    assert not qc.check_bullet(ORIGINAL, long).ok                                # too long


def test_rejects_markdown_and_bullets():
    assert not qc.check_bullet(ORIGINAL, "**Built** a Python service cutting invoice time 40% for 12 clients").ok
    assert not qc.check_bullet(ORIGINAL, "- Built a Python service cutting invoice time 40% for 12 clients").ok


def test_rejects_empty():
    assert not qc.check_bullet(ORIGINAL, "   ").ok


def test_synonym_swap_is_allowed():
    rewritten = "Developed a Python service reducing invoice processing time 40% across 12 clients"
    assert qc.check_bullet(ORIGINAL, rewritten).ok


def test_placeholder_check_finds_todos():
    resume = {"header": {"name": "Test Candidate"}, "experience": [
        {"bullets": [{"text": "TODO: fill this in"}]}]}
    result = qc.check_placeholders(resume)
    assert not result.ok
    assert "experience[0].bullets[0].text" in result.reasons[0]


def test_placeholder_check_ignores_readme_and_passes_clean_resume():
    resume = {"_README": ["TODO: this is instructions, not content"],
              "header": {"name": "Test Candidate"},
              "experience": [{"bullets": [{"text": "Built a thing"}]}]}
    assert qc.check_placeholders(resume).ok


def test_hyphenated_tech_term_cannot_evade_the_fabrication_check():
    """Regression: 'kubernetes-based' tokenized as one word, matched nothing in
    TECH_TOKENS, and let a fabricated Kubernetes through."""
    original = "Built a Python service that cut invoice processing time by 40%"
    lie = "Built a Kubernetes-based Python service cutting invoice time by 40%"
    result = qc.check_bullet(original, lie)
    assert not result.ok
    assert any("kubernetes" in r for r in result.reasons)


def test_legitimately_hyphenated_tech_name_still_round_trips():
    """The fix must not break tech names that contain a hyphen."""
    original = "Trained models with scikit-learn on 12 datasets"
    rewritten = "Used scikit-learn to train models across 12 datasets"
    assert qc.check_bullet(original, rewritten).ok
