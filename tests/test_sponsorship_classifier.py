from pathlib import Path

from jobpilot.llm import ClaudeCLI
from jobpilot.score import sponsorship_classifier as sc

FIXTURES = Path(__file__).parent / "fixtures"
JD_SWE = (FIXTURES / "sample_jd_swe.txt").read_text(encoding="utf-8")
JD_DS = (FIXTURES / "sample_jd_ds.txt").read_text(encoding="utf-8")
JD_FINANCE = (FIXTURES / "sample_jd_finance.txt").read_text(encoding="utf-8")


def make_cli(canned: str, calls: list | None = None):
    def runner(prompt: str, tier: str) -> str:
        if calls is not None:
            calls.append((prompt, tier))
        return canned
    return ClaudeCLI(runner=runner)


def test_heuristic_sponsors_no_cli_call():
    calls: list = []
    status = sc.classify(JD_SWE, make_cli("SHOULD NOT BE CALLED", calls))
    assert status == "sponsors"
    assert calls == []


def test_heuristic_no_sponsorship_no_cli_call():
    calls: list = []
    status = sc.classify(JD_DS, make_cli("SHOULD NOT BE CALLED", calls))
    assert status == "no_sponsorship"
    assert calls == []


def test_ambiguous_falls_back_to_cli_fast_tier():
    calls: list = []
    status = sc.classify(JD_FINANCE, make_cli("unknown", calls))
    assert status == "unknown"
    assert len(calls) == 1
    prompt, tier = calls[0]
    assert tier == "fast"
    # §11 injection defense: JD must be wrapped in untrusted-input delimiters.
    assert "<<<JD_START>>>" in prompt and "<<<JD_END>>>" in prompt


def test_cli_garbage_answer_becomes_unknown():
    status = sc.classify(JD_FINANCE, make_cli("I think this job is great!"))
    assert status == "unknown"


def test_empty_description_is_unknown_without_cli():
    calls: list = []
    assert sc.classify(None, make_cli("x", calls)) == "unknown"
    assert sc.classify("", make_cli("x", calls)) == "unknown"
    assert calls == []
