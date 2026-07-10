from datetime import datetime, timezone
from pathlib import Path

from jobpilot.ingest.github_repos import (
    GithubReposIngester,
    _parse_posted,
    parse_readme,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "new_grad_readme.md").read_text(encoding="utf-8")
NOW = datetime(2026, 7, 9, tzinfo=timezone.utc)


def test_parse_readme_extracts_open_rows():
    jobs = parse_readme(FIXTURE, now=NOW)
    companies = [j["company"] for j in jobs]
    # Initech is closed (lock emoji) and must be skipped.
    assert companies == ["Acme Corp", "Acme Corp", "Globex", "Hooli", "Umbrella", "Stark Industries"]


def test_no_sponsorship_marker_sets_status_and_is_stripped():
    jobs = parse_readme(FIXTURE, now=NOW)
    stark = next(j for j in jobs if j["company"] == "Stark Industries")
    assert stark["sponsorship_status"] == "no_sponsorship"
    assert stark["title"] == "Software Engineer"
    acme = jobs[0]
    assert acme["sponsorship_status"] is None


def test_manual_classification_survives_reingest(conn):
    _ingester_with_fixture().ingest(conn)
    row = conn.execute(
        "SELECT id, sponsorship_status FROM jobs WHERE company = 'Stark Industries'"
    ).fetchone()
    assert row["sponsorship_status"] == "no_sponsorship"
    # A manual/dashboard override must win over the source marker on re-ingest.
    conn.execute("UPDATE jobs SET sponsorship_status = 'sponsors' WHERE id = ?", (row["id"],))
    conn.commit()
    _ingester_with_fixture().ingest(conn)
    after = conn.execute("SELECT sponsorship_status FROM jobs WHERE id = ?", (row["id"],)).fetchone()
    assert after["sponsorship_status"] == "sponsors"


def test_continuation_row_inherits_company():
    jobs = parse_readme(FIXTURE, now=NOW)
    backend = next(j for j in jobs if j["title"] == "Backend Engineer I")
    assert backend["company"] == "Acme Corp"
    assert backend["url"] == "https://job-boards.greenhouse.io/acme/jobs/67890"


def test_prefers_ats_link_over_aggregator():
    jobs = parse_readme(FIXTURE, now=NOW)
    acme = jobs[0]
    assert acme["url"] == "https://job-boards.greenhouse.io/acme/jobs/12345"


def test_location_and_remote_flags():
    jobs = parse_readme(FIXTURE, now=NOW)
    globex = next(j for j in jobs if j["company"] == "Globex")
    assert globex["remote"] is True
    hooli = next(j for j in jobs if j["company"] == "Hooli")
    assert "Palo Alto, CA" in hooli["location"] and "Seattle, WA" in hooli["location"]


def test_posted_date_parsing():
    assert _parse_posted("5d", now=NOW) == "2026-07-04"
    assert _parse_posted("2mo", now=NOW) == "2026-05-10"
    # A month/day later in the year than today means it was last year.
    assert _parse_posted("Sep 25", now=NOW) == "2025-09-25"
    assert _parse_posted("Jan 03", now=NOW) == "2026-01-03"
    assert _parse_posted("nonsense", now=NOW) is None


def _ingester_with_fixture():
    ingester = GithubReposIngester({"enabled": True, "repos": ["fake/repo"]})
    ingester.fetch_readme = lambda repo: FIXTURE
    return ingester


def test_ingest_writes_rows(conn):
    result = _ingester_with_fixture().ingest(conn)
    assert result.new == 5  # Umbrella duplicates Globex's URL -> skipped
    assert result.skipped == 1
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    assert count == 5


def test_reingest_is_idempotent(conn):
    _ingester_with_fixture().ingest(conn)
    result = _ingester_with_fixture().ingest(conn)
    assert result.new == 0
    assert result.updated == 5
    count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    assert count == 5


def test_reingest_preserves_scoring_fields(conn):
    _ingester_with_fixture().ingest(conn)
    conn.execute("UPDATE jobs SET fit_score = 88.0, sponsorship_status = 'sponsors' WHERE id = 1")
    conn.commit()
    _ingester_with_fixture().ingest(conn)
    row = conn.execute("SELECT fit_score, sponsorship_status FROM jobs WHERE id = 1").fetchone()
    assert row["fit_score"] == 88.0
    assert row["sponsorship_status"] == "sponsors"
