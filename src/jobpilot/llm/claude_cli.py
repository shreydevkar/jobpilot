"""The only language-model integration point in JobPilot (PLAN.md §10).

Shells out to the local `claude` CLI in headless mode on the user's existing
subscription. No LLM API, no API keys, no local models. Includes the §10.1
subscription-aware throttle so batch jobs can't lock the user out of
Claude Code for the rest of their usage window.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections import deque

from jobpilot.llm import cache

# Verified against claude CLI 2.1.205: `--model haiku` accepts the alias.
# 'default' omits --model entirely and uses the session default model.
TIER_MODEL_FLAG = {"fast": ["--model", "haiku"], "default": []}

MAX_CALLS_PER_MINUTE = 10
MAX_CALLS_PER_HOUR = 200
BACKOFF_SECONDS = (30, 60, 120)
# A batched prompt (several JDs) legitimately takes minutes on the slower tiers.
# 120s was too tight: batches timed out and fell back to per-job calls, which
# burned ~6x the quota to do the same work.
CALL_TIMEOUT_SECONDS = 300

_RATE_LIMIT_HINTS = ("rate limit", "usage limit", "quota", "too many requests", "overloaded")
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class ClaudeCLIError(RuntimeError):
    """CLI missing, not authenticated, or a call failed after retry."""


class QuotaExhausted(RuntimeError):
    """Subscription usage window hit; caller must abort the batch (§10.1)."""


def _default_runner(prompt: str, tier: str) -> str:
    exe = shutil.which("claude")
    if exe is None:
        raise ClaudeCLIError(
            "`claude` CLI not found. Install Claude Code and log in — JobPilot "
            "uses it for all language-model steps (no API key needed)."
        )
    proc = subprocess.run(
        [exe, "-p", *TIER_MODEL_FLAG[tier]],
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=CALL_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        lowered = err.lower()
        if any(hint in lowered for hint in _RATE_LIMIT_HINTS):
            raise QuotaExhausted(err[:200])
        # Do not echo the prompt back in errors — it may contain JD text only.
        raise ClaudeCLIError(f"claude CLI exited {proc.returncode}: {err[:200]}")
    return proc.stdout.strip()


class ClaudeCLI:
    """Throttled, cached access to `claude -p`.

    `runner` is injectable so tests never touch the real binary (§16).
    """

    def __init__(self, conn=None, runner=None, clock=time.monotonic, sleep=time.sleep):
        self._conn = conn
        self._runner = runner or _default_runner
        self._clock = clock
        self._sleep = sleep
        self._minute_window: deque[float] = deque()
        self._hour_window: deque[float] = deque()
        self.calls_made = 0

    def ask(self, prompt: str, tier: str = "fast") -> str:
        if tier not in TIER_MODEL_FLAG:
            raise ValueError(f"unknown tier: {tier}")
        if self._conn is not None:
            cached = cache.get(self._conn, prompt, tier)
            if cached is not None:
                return cached

        self._throttle()
        response = self._call_with_backoff(prompt, tier)
        self.calls_made += 1

        if self._conn is not None:
            cache.put(self._conn, prompt, tier, response)
        return response

    def ask_json(self, prompt: str, tier: str = "fast") -> dict | list:
        """ask() + JSON parse, with one reprompt retry on malformed output."""
        text = self.ask(prompt, tier)
        try:
            return self._parse_json(text)
        except json.JSONDecodeError:
            retry = self.ask(
                prompt + "\n\nIMPORTANT: your previous reply was not valid JSON. "
                "Return ONLY valid JSON, no prose, no markdown fences.",
                tier,
            )
            return self._parse_json(retry)

    @staticmethod
    def _parse_json(text: str) -> dict | list:
        cleaned = _JSON_FENCE.sub("", text.strip()).strip()
        return json.loads(cleaned)

    def _call_with_backoff(self, prompt: str, tier: str) -> str:
        for i, backoff in enumerate((*BACKOFF_SECONDS, None)):
            try:
                return self._runner(prompt, tier)
            except QuotaExhausted:
                if backoff is None:
                    break
                self._sleep(backoff)
        raise QuotaExhausted(
            "Claude subscription usage window hit. Batch aborted; partial progress "
            "is saved (cached). Re-run in a while — typically the window resets "
            "within a few hours."
        )

    def _throttle(self) -> None:
        while True:
            now = self._clock()
            while self._minute_window and now - self._minute_window[0] > 60:
                self._minute_window.popleft()
            while self._hour_window and now - self._hour_window[0] > 3600:
                self._hour_window.popleft()
            if len(self._minute_window) < MAX_CALLS_PER_MINUTE and len(self._hour_window) < MAX_CALLS_PER_HOUR:
                break
            oldest_relevant = (
                self._minute_window[0] + 60
                if len(self._minute_window) >= MAX_CALLS_PER_MINUTE
                else self._hour_window[0] + 3600
            )
            self._sleep(max(0.1, oldest_relevant - now))
        stamp = self._clock()
        self._minute_window.append(stamp)
        self._hour_window.append(stamp)
