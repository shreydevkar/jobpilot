"""ATS ingesters (Greenhouse/Lever/Ashby) parse public API payloads and, unlike
the GitHub-repo listings, arrive with real JD text attached."""

from pathlib import Path

import pytest

from jobpilot.ingest import ashby, greenhouse, lever

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_greenhouse_parses_and_unescapes_html():
    rows = greenhouse.parse_jobs(_fixture("greenhouse_jobs.json"), "acme")
    assert len(rows) == 2  # the id-less posting is skipped
    swe = rows[0]
    assert swe["company"] == "Acme Corp"
    assert swe["title"] == "Software Engineer, New Grad"
    assert swe["location"] == "San Francisco, CA"
    assert swe["posted_at"] == "2026-07-01"
    assert "Python and SQL required" in swe["description"]
    assert "<strong>" not in swe["description"]  # HTML stripped, not just unescaped
    assert rows[1]["remote"] is True  # "Remote - US"


def test_lever_merges_description_lists_and_additional():
    rows = lever.parse_jobs(_fixture("lever_postings.json"), "globex")
    assert len(rows) == 1  # posting without hostedUrl skipped
    job = rows[0]
    assert job["title"] == "Backend Engineer, New Grad"
    assert job["location"] == "New York, NY"
    assert job["posted_at"] == "2026-07-01"
    assert "distributed systems" in job["description"]
    assert "BS in CS" in job["description"]        # from lists[].content
    assert "sponsors H-1B" in job["description"]   # from additionalPlain


def test_ashby_prefers_plain_text_and_falls_back_to_html():
    rows = ashby.parse_jobs(_fixture("ashby_jobs.json"), "hooli")
    assert len(rows) == 2
    ml = rows[0]
    assert ml["description"] == "Train and evaluate deep learning models with PyTorch."
    platform = rows[1]
    assert platform["remote"] is True
    assert "Kubernetes and Terraform." in platform["description"]
    assert "evil()" not in platform["description"]  # <script> dropped


@pytest.mark.parametrize(
    "module, fixture, company, expected",
    [
        (greenhouse, "greenhouse_jobs.json", "acme", 2),
        (lever, "lever_postings.json", "globex", 1),
        (ashby, "ashby_jobs.json", "hooli", 2),
    ],
)
def test_ats_ingest_is_idempotent(conn, module, fixture, company, expected):
    payload = _fixture(fixture)
    cls = {
        greenhouse: greenhouse.GreenhouseIngester,
        lever: lever.LeverIngester,
        ashby: ashby.AshbyIngester,
    }[module]

    def make():
        ing = cls({"enabled": True, "companies": [company]})
        ing.fetch = lambda url: payload
        return ing

    first = make().ingest(conn)
    assert first.new == expected
    second = make().ingest(conn)
    assert second.new == 0 and second.updated == expected
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == expected


def test_ats_jobs_arrive_with_descriptions(conn):
    payload = _fixture("greenhouse_jobs.json")
    ing = greenhouse.GreenhouseIngester({"enabled": True, "companies": ["acme"]})
    ing.fetch = lambda url: payload
    ing.ingest(conn)
    missing = conn.execute("SELECT COUNT(*) FROM jobs WHERE description IS NULL").fetchone()[0]
    assert missing == 0  # this is the whole point of the ATS ingesters
