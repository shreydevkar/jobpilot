import re

import pytest
from fastapi.testclient import TestClient

from jobpilot import db
from jobpilot.dashboard import breakdown, queries
from jobpilot.dashboard.app import create_app

REASONING = """track=swe
skill_match: 0.50 x 0.35 = 0.175
seniority_match: 1.00 x 0.20 = 0.200
location_match: no signal (excluded)
(renormalized over 0.90 of total weight)
matched skills: python; sql
missing skills: kubernetes"""


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "dash.db"
    conn = db.connect(path)
    db.init(conn)
    conn.executemany(
        "INSERT INTO jobs (source, external_id, company, title, location, remote, url, "
        "description, posted_at, ingested_at, sponsorship_status, track, fit_score, fit_reasoning) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("greenhouse", "a1", "Acme", "Software Engineer, New Grad", "San Francisco, CA", 0,
             "https://x/1", "Python and SQL.", "2026-07-01", "2026-07-01", "sponsors", "swe", 82.0, REASONING),
            ("greenhouse", "a2", "Globex", "Data Scientist I", "Remote", 1,
             "https://x/2", "pandas.", "2026-07-02", "2026-07-02", "unknown", "ds", 71.0, REASONING),
            ("github_repos", "a3", "Initech", "Backend Engineer", "Austin, TX", 0,
             "https://x/3", None, "2026-06-20", "2026-06-20", "no_sponsorship", "swe", 88.0, None),
            ("github_repos", "a4", "Tesla", "Software Engineer", "Fremont, CA", 0,
             "https://x/4", None, "2026-07-03", "2026-07-03", "sponsors", "swe", 40.0, None),
        ],
    )
    conn.execute("INSERT INTO requirements (job_id, kind, text, category) VALUES (1, 'must_have', 'Python', 'skill')")
    conn.execute("INSERT INTO requirements (job_id, kind, text, category) VALUES (1, 'disqualifier', 'US citizen', 'auth')")
    conn.commit()
    conn.close()
    return TestClient(create_app(db_path=path))


def test_home_renders_stats_and_top_jobs(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Top unapplied jobs" in r.text
    assert "Acme" in r.text
    # Needs-review section surfaces the high-fit unknown-sponsorship job.
    assert "Needs review" in r.text and "Globex" in r.text


def test_jobs_page_default_excludes_no_sponsorship(client):
    """§14.4: the whole point. Initech scores 88 but explicitly refuses sponsorship."""
    r = client.get("/jobs")
    assert r.status_code == 200
    assert "Acme" in r.text
    assert "Initech" not in r.text


def _checkbox(html: str, name: str, value: str) -> str:
    """The rendered <input type=checkbox> tag, ignoring hidden carry-forward inputs."""
    m = re.search(
        rf'<input type="checkbox"\s+name="{name}"\s+value="{value}"[^>]*>',
        html, re.DOTALL,
    )
    assert m, f"no checkbox for {name}={value}"
    return m.group(0)


def test_sponsorship_checkbox_defaults(client):
    html = client.get("/jobs").text
    assert "checked" in _checkbox(html, "sponsorship", "sponsors")
    assert "checked" in _checkbox(html, "sponsorship", "unknown")
    assert "checked" not in _checkbox(html, "sponsorship", "no_sponsorship")


def test_tooltip_text_present(client):
    r = client.get("/jobs")
    assert "F-1 default" in r.text


def test_explicitly_including_no_sponsorship_shows_it(client):
    r = client.get("/jobs?sponsorship=no_sponsorship&min_score=0")
    assert "Initech" in r.text
    assert "Acme" not in r.text


def test_min_score_filter(client):
    assert "Tesla" not in client.get("/jobs").text          # 40 < default 60
    assert "Tesla" in client.get("/jobs?min_score=0&sponsorship=sponsors").text


def test_all_sort_options_render(client):
    for sort in queries.SORT_OPTIONS:
        r = client.get(f"/jobs?sort={sort}&min_score=0")
        assert r.status_code == 200, sort


def test_sort_by_company_orders_alphabetically(client):
    r = client.get("/jobs?sort=company&min_score=0&sponsorship=sponsors&sponsorship=unknown")
    assert r.text.index("Acme") < r.text.index("Globex") < r.text.index("Tesla")


def test_invalid_sort_falls_back_to_default(client):
    r = client.get("/jobs?sort=; DROP TABLE jobs")
    assert r.status_code == 200
    assert client.get("/jobs").status_code == 200  # table still there


def test_keyword_search_matches_description(client):
    r = client.get("/jobs?keyword=pandas&min_score=0&sponsorship=unknown")
    assert "Globex" in r.text and "Acme" not in r.text


def test_job_detail_renders_breakdown_and_requirements(client):
    r = client.get("/jobs/1")
    assert r.status_code == 200
    assert "Fit breakdown" in r.text
    assert "skill match" in r.text        # underscores replaced for display
    assert "0.175" in r.text              # contribution
    assert "no signal" in r.text          # excluded component
    assert "Disqualifiers" in r.text and "US citizen" in r.text


def test_job_detail_without_description_explains_why(client):
    r = client.get("/jobs/3")
    assert "renders its JD in JavaScript" in r.text


def test_job_detail_404(client):
    assert client.get("/jobs/9999").status_code == 404


def test_rejects_non_localhost_host_header(client):
    r = client.get("/", headers={"host": "evil.example.com"})
    assert r.status_code == 403
    assert "local-only" in r.text


def test_breakdown_parser():
    rows, notes = breakdown.parse(REASONING)
    assert rows[0] == {"name": "skill_match", "value": "0.50", "weight": "0.35",
                       "contribution": "0.175", "excluded": False}
    assert rows[2] == {"name": "location_match", "excluded": True}
    assert any("renormalized" in n for n in notes)
    assert any("matched skills" in n for n in notes)


def test_breakdown_parser_handles_none():
    assert breakdown.parse(None) == ([], [])


def test_applications_page_renders_all_kanban_columns(client):
    r = client.get("/applications")
    assert r.status_code == 200
    for label in ("Tailored", "Prefilled", "Submitted", "OA", "Phone", "Onsite", "Offer", "Rejected", "Ghosted"):
        assert f">{label}<" in r.text


def test_applications_page_shows_cards_and_followup_flag(client):
    conn = db.connect(client.app.state.db_path)
    conn.execute(
        "INSERT INTO applications (job_id, status, submitted_at, last_updated) "
        "VALUES (1, 'submitted', date('now','-10 days'), date('now'))"
    )
    conn.commit()
    conn.close()

    r = client.get("/applications")
    assert "Acme" in r.text
    assert "follow up" in r.text  # submitted 10 days ago, no response


def test_kanban_move_rejects_invalid_transition(client):
    conn = db.connect(client.app.state.db_path)
    conn.execute("INSERT INTO applications (job_id, status, last_updated) VALUES (1,'tailored',date('now'))")
    conn.commit()
    conn.close()

    ok = client.post("/applications/1/status", data={"status": "prefilled"})
    assert ok.status_code == 200 and ok.json()["status"] == "prefilled"

    bad = client.post("/applications/1/status", data={"status": "offer"})
    assert bad.status_code == 400
    assert "cannot move" in bad.json()["detail"]


def test_settings_page_renders_current_config(client):
    """GET only — POSTing here would rewrite the developer's real config/."""
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Scoring weights" in r.text
    assert "I require visa sponsorship" in r.text
    assert 'name="enabled__greenhouse"' in r.text
