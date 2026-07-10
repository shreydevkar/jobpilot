import json
import re

import pytest

from jobpilot import db
from jobpilot.llm import ClaudeCLI

_BATCH_BULLET_RE = re.compile(r'<<<BULLET id="([^"]+)">>>\s*\n(.*?)\n\s*<<<END id="\1">>>', re.S)


def echo_bullets(prompt: str, tier: str = "default") -> str:
    """A fake runner that returns each bullet unchanged.

    Speaks both prompt shapes — the batch JSON array and the single-bullet line —
    so a test asserts on rewrite *coverage* without depending on which one
    bullet_rewriter chose. An unchanged bullet always passes quality_check.
    """
    if "<<<BULLET" in prompt:
        return json.dumps([{"id": bid, "text": text.strip()}
                           for bid, text in _BATCH_BULLET_RE.findall(prompt)])
    return prompt.split("Original bullet:")[1].split("OUTPUT FORMAT")[0].strip()


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "test.db")
    db.init(connection)
    yield connection
    connection.close()


def fast_cli(runner, **kwargs) -> ClaudeCLI:
    """A ClaudeCLI whose §10.1 throttle sleeps on a fake clock.

    Without this, a test that makes more than 10 calls really waits a minute.
    """
    now = [0.0]

    def clock():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    return ClaudeCLI(runner=runner, clock=clock, sleep=sleep, **kwargs)
