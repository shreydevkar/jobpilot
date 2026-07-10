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
