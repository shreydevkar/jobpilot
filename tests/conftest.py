import pytest

from jobpilot import db
from jobpilot.llm import ClaudeCLI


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
