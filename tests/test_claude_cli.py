import pytest

from jobpilot.llm import ClaudeCLI, QuotaExhausted
from jobpilot.llm.claude_cli import MAX_CALLS_PER_MINUTE


def test_cache_prevents_second_call(conn):
    calls = []

    def runner(prompt, tier):
        calls.append(prompt)
        return "answer"

    cli = ClaudeCLI(conn=conn, runner=runner)
    assert cli.ask("hello", tier="fast") == "answer"
    assert cli.ask("hello", tier="fast") == "answer"
    assert len(calls) == 1  # second hit served from llm_cache

    # Different tier -> different cache key -> real call.
    cli.ask("hello", tier="default")
    assert len(calls) == 2


def test_quota_backoff_then_abort():
    sleeps = []

    def runner(prompt, tier):
        raise QuotaExhausted("usage limit reached")

    cli = ClaudeCLI(runner=runner, sleep=sleeps.append)
    with pytest.raises(QuotaExhausted, match="Batch aborted"):
        cli.ask("hello")
    assert sleeps == [30, 60, 120]  # §10.1 exponential backoff


def test_throttle_sleeps_after_burst():
    fake_now = [0.0]
    sleeps = []

    def clock():
        return fake_now[0]

    def sleep(s):
        sleeps.append(s)
        fake_now[0] += s

    cli = ClaudeCLI(runner=lambda p, t: "ok", clock=clock, sleep=sleep)
    for i in range(MAX_CALLS_PER_MINUTE + 1):
        cli.ask(f"prompt {i}")
    assert sleeps, "11th call within the same minute must wait"
    assert sum(sleeps) >= 59  # pushed past the 60s window


def test_ask_json_retries_once_on_bad_json():
    responses = iter(["not json at all", '{"ok": true}'])
    cli = ClaudeCLI(runner=lambda p, t: next(responses))
    assert cli.ask_json("gimme json") == {"ok": True}
