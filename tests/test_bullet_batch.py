import json

import pytest

from jobpilot.llm import ClaudeCLIError
from jobpilot.tailor import bullet_rewriter as br

JOB = {"id": 1, "company": "Acme", "title": "Data Scientist", "description": "Python and SQL."}

RESUME = {
    "experience": [{
        "company": "Centrum", "title": "Analyst", "dates": "Jul 2025 - Aug 2025",
        "bullets": [
            {"id": "c-1", "text": "Built a 20-year financial model for a BESS project using Python."},
            {"id": "c-2", "text": "Researched market potential and regulatory frameworks for decisions."},
        ],
    }],
    "projects": [{
        "name": "GridOS", "dates": "2026",
        "bullets": [{"id": "g-1", "text": "Engineered a deterministic output layer for reproducible results."}],
    }],
}


class RecordingCLI:
    """Counts calls and serves scripted responses per prompt kind."""

    def __init__(self, batch_response=None, single_response=None, batch_raises=None):
        self.batch_response = batch_response
        self.single_response = single_response
        self.batch_raises = batch_raises
        self.batch_calls = 0
        self.single_calls = 0

    def ask(self, prompt, tier="fast"):
        self.single_calls += 1
        return self.single_response or "A rewritten bullet with plenty of words here."

    def ask_json(self, prompt, tier="fast"):
        self.batch_calls += 1
        if self.batch_raises:
            raise self.batch_raises
        return self.batch_response


def _ok_batch():
    return [
        {"id": "c-1", "text": "Built a 20-year financial model for a BESS project with Python."},
        {"id": "c-2", "text": "Researched market potential and regulatory frameworks driving decisions."},
        {"id": "g-1", "text": "Engineered a deterministic output layer producing reproducible results."},
    ]


def test_batch_rewrites_every_bullet_in_one_call():
    cli = RecordingCLI(batch_response=_ok_batch())
    tailored, results, _ = br.tailor_resume(RESUME, JOB, None, cli)

    assert cli.batch_calls == 1
    assert cli.single_calls == 0          # the whole point: 1 call, not 3
    assert len(results) == 3
    assert all(r.rewritten for r in results)


def test_batch_output_still_passes_the_fabrication_gate():
    """Batching must not weaken quality_check. A fabricated skill is still rejected."""
    poisoned = _ok_batch()
    poisoned[0]["text"] = "Built a 20-year financial model for a BESS project using Kubernetes."
    cli = RecordingCLI(batch_response=poisoned)

    _, results, _ = br.tailor_resume(RESUME, JOB, None, cli)
    c1 = next(r for r in results if r.bullet_id == "c-1")
    assert not c1.rewritten
    assert c1.final == RESUME["experience"][0]["bullets"][0]["text"]   # original kept
    assert any("kubernetes" in reason for reason in c1.reasons)


def test_missing_id_falls_back_to_a_single_call():
    cli = RecordingCLI(batch_response=[b for b in _ok_batch() if b["id"] != "g-1"])
    _, results, _ = br.tailor_resume(RESUME, JOB, None, cli)

    assert cli.batch_calls == 1
    assert cli.single_calls == 1          # only the missing bullet
    assert len(results) == 3


def test_invented_id_is_ignored():
    """A model that returns an id we never asked for has probably blended bullets."""
    response = _ok_batch() + [{"id": "not-a-bullet", "text": "Something invented entirely."}]
    cli = RecordingCLI(batch_response=response)
    candidates = br.batch_candidates(br._all_bullets(RESUME, ("experience", "projects")), "summary", cli)
    assert set(candidates) == {"c-1", "c-2", "g-1"}


def test_malformed_json_falls_back_to_per_bullet():
    cli = RecordingCLI(batch_raises=json.JSONDecodeError("bad", "doc", 0))
    _, results, _ = br.tailor_resume(RESUME, JOB, None, cli)

    assert cli.batch_calls == 1
    assert cli.single_calls == 3          # every bullet retried alone
    assert len(results) == 3


def test_cli_error_falls_back_to_per_bullet():
    cli = RecordingCLI(batch_raises=ClaudeCLIError("boom"))
    _, results, _ = br.tailor_resume(RESUME, JOB, None, cli)
    assert cli.single_calls == 3


def test_non_list_response_falls_back():
    cli = RecordingCLI(batch_response={"id": "c-1", "text": "not a list"})
    _, results, _ = br.tailor_resume(RESUME, JOB, None, cli)
    assert cli.single_calls == 3


def test_quota_exhausted_aborts_rather_than_degrading():
    """§10.1: a quota error must stop the run, not silently fan out into 3x the calls."""
    from jobpilot.llm import QuotaExhausted

    cli = RecordingCLI(batch_raises=QuotaExhausted("window hit"))
    with pytest.raises(QuotaExhausted):
        br.tailor_resume(RESUME, JOB, None, cli)
    assert cli.single_calls == 0


def test_batch_can_be_disabled():
    cli = RecordingCLI()
    br.tailor_resume(RESUME, JOB, None, cli, batch=False)
    assert cli.batch_calls == 0
    assert cli.single_calls == 3


def test_chunking_splits_large_resumes(monkeypatch):
    monkeypatch.setattr(br, "BULLET_BATCH_SIZE", 2)
    cli = RecordingCLI(batch_response=_ok_batch())
    br.batch_candidates(br._all_bullets(RESUME, ("experience", "projects")), "summary", cli)
    assert cli.batch_calls == 2   # 3 bullets, size 2 -> two chunks
