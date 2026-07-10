import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobpilot import db
from jobpilot.dashboard.app import create_app

SKELETON = Path(__file__).parent / "fixtures" / "resume_skeleton.json"


@pytest.fixture
def skeleton_resume(monkeypatch):
    """Point the app at an unfilled resume. Without this, the tailor action would
    invoke the REAL claude binary against the developer's real resume."""
    from jobpilot.tailor import resume_builder

    monkeypatch.setattr(resume_builder, "RESUME_BASE_PATH", SKELETON)
    return SKELETON


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "dash.db"
    conn = db.connect(path)
    db.init(conn)
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, "
        "ingested_at, sponsorship_status, track, fit_score) VALUES "
        "(1,'greenhouse','x','Acme','Software Engineer',"
        "'https://job-boards.greenhouse.io/acme/jobs/1','Python.','2026-07-01','unknown','swe',70.0),"
        "(2,'github_repos','y','Tesla','Software Engineer',"
        "'https://tesla.com/careers/job/2','Cars.','2026-07-01','unknown','swe',70.0)"
    )
    conn.commit()
    conn.close()
    with TestClient(create_app(db_path=path)) as c:
        yield c


def _db(client):
    return db.connect(client.app.state.db_path)


def test_set_sponsorship_updates_row(client):
    r = client.post("/actions/sponsorship/1", data={"status": "sponsors"})
    assert r.status_code == 200
    assert "Marked as sponsors" in r.text
    conn = _db(client)
    assert conn.execute("SELECT sponsorship_status FROM jobs WHERE id=1").fetchone()[0] == "sponsors"
    conn.close()


def test_set_sponsorship_rejects_bad_status(client):
    assert client.post("/actions/sponsorship/1", data={"status": "maybe"}).status_code == 400


def test_dismiss_soft_hides_job(client):
    client.post("/actions/dismiss/1")
    conn = _db(client)
    assert conn.execute("SELECT dismissed FROM jobs WHERE id=1").fetchone()[0] == 1
    conn.close()
    # And it disappears from the Jobs page, which hides dismissed by default.
    assert "Acme" not in client.get("/jobs").text


def test_mark_applied_creates_application(client):
    client.post("/actions/mark_applied/1")
    conn = _db(client)
    row = conn.execute("SELECT status, submitted_at FROM applications WHERE job_id=1").fetchone()
    conn.close()
    assert row["status"] == "submitted" and row["submitted_at"]


def test_mark_applied_is_idempotent(client):
    client.post("/actions/mark_applied/1")
    client.post("/actions/mark_applied/1")
    conn = _db(client)
    assert conn.execute("SELECT COUNT(*) FROM applications WHERE job_id=1").fetchone()[0] == 1
    conn.close()


def test_download_404_before_tailoring(client):
    assert client.get("/actions/download/1").status_code == 404


def test_prefill_refuses_untailored_job_without_opening_a_browser(client):
    """Precondition failure must be a toast, not a browser window that dies."""
    r = client.post("/actions/prefill/1")
    assert r.status_code == 200
    assert "no tailored resume" in r.text
    assert not client.app.state.queue.tasks  # nothing was enqueued


def test_prefill_refuses_unsupported_ats(client):
    r = client.post("/actions/prefill/2")
    assert "unsupported ATS" in r.text
    assert not client.app.state.queue.tasks


def test_tailor_action_404_for_missing_job(client):
    assert client.post("/actions/tailor/999").status_code == 404


def test_tailor_action_enqueues_and_reports_error_for_skeleton_resume(client, skeleton_resume):
    """An unfilled resume must fail cleanly in the worker (not crash the server),
    with a redacted error — and without spending a single claude CLI call."""
    r = client.post("/actions/tailor/1")
    assert r.status_code == 200 and "Tailoring started" in r.text

    queue = client.app.state.queue
    deadline = time.time() + 5
    while time.time() < deadline:
        tasks = list(queue.tasks.values())
        if tasks and tasks[0].status in ("done", "error"):
            break
        time.sleep(0.05)

    task = list(queue.tasks.values())[0]
    assert task.status == "error"
    assert "placeholder" in task.error.lower()
    assert "Traceback" not in task.error  # §2: no stack traces leak


def test_home_has_an_autopilot_button(client):
    body = client.get("/").text
    assert 'hx-post="/actions/autopilot"' in body
    assert "Autopilot" in body


@pytest.mark.parametrize("kind", ["tailor", "screen", "autopilot", "refresh", "prefill"])
def test_sse_client_reports_completion_for_every_task_kind(client, kind):
    """A background task that finishes with no toast is indistinguishable from one
    that hung. Every kind queued anywhere must be handled in the task.done listener."""
    body = client.get("/").text
    assert f"d.kind === '{kind}'" in body


def _drain(client, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        tasks = list(client.app.state.queue.tasks.values())
        if tasks and all(t.status in ("done", "error") for t in tasks):
            return tasks
        time.sleep(0.05)
    return list(client.app.state.queue.tasks.values())


def test_autopilot_enqueues_and_reports(client, skeleton_resume):
    """A skeleton resume fails the placeholder check BEFORE any claude call (§11),
    so this exercises the whole loop without spending a single CLI call."""
    r = client.post("/actions/autopilot", data={"top": 5, "min_score": 70})
    assert r.status_code == 200 and "Autopilot started" in r.text

    task = _drain(client)[0]
    assert task.status == "done", task.error
    assert task.result["tailored"] == 0
    assert task.result["failed"] == 2       # both seeded jobs qualify, both have no real resume
    assert task.result["calls"] == 0        # the placeholder gate ran first


def test_autopilot_skips_jobs_below_min_score(client, skeleton_resume):
    r = client.post("/actions/autopilot", data={"top": 5, "min_score": 99})
    assert r.status_code == 200

    task = _drain(client)[0]
    assert task.status == "done"
    assert task.result["tailored"] == 0
    assert "nothing above that score" in task.result["message"]


def test_autopilot_skips_already_applied_jobs(client, skeleton_resume):
    conn = _db(client)
    conn.execute("INSERT INTO applications (job_id, status, last_updated) VALUES (1,'tailored','x')")
    conn.commit()
    conn.close()

    client.post("/actions/autopilot", data={"top": 5, "min_score": 70})
    task = _drain(client)[0]
    assert task.result["failed"] == 1       # job 1 already has an application row


def test_autopilot_clamps_a_runaway_top(client, skeleton_resume):
    """A huge N would burn the subscription usage window (§10.1)."""
    r = client.post("/actions/autopilot", data={"top": 9999, "min_score": 70})
    assert "up to 25 jobs" in r.text


def test_job_detail_hides_strength_panel_for_skeleton_resume(client, skeleton_resume):
    r = client.get("/jobs/1")
    assert "Application strength" in r.text
    assert "resume_base.json" in r.text  # the explain-why message, not a fake score


def test_job_detail_shows_strength_score_for_filled_resume(client):
    """With the real resume filled in, the panel shows a number, not a nudge."""
    r = client.get("/jobs/1")
    assert "Application strength" in r.text
    assert "/ 100" in r.text
    assert "resume_base.json" not in r.text


def test_events_route_is_registered(client):
    # Don't open the stream: it never ends, and TestClient would block forever.
    paths = client.get("/openapi.json").json()["paths"]
    assert "/events" in paths
    assert "/actions/tailor/{job_id}" in paths


def test_event_bus_fans_out_to_subscribers():
    import asyncio

    from jobpilot.dashboard.background import EventBus

    async def scenario():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        a, b = bus.subscribe(), bus.subscribe()
        bus.publish({"type": "task.done", "job_id": 7})
        await asyncio.sleep(0)  # let call_soon_threadsafe callbacks run
        return await a.get(), await b.get()

    ev_a, ev_b = asyncio.run(scenario())
    assert ev_a == ev_b == {"type": "task.done", "job_id": 7}


def test_task_queue_captures_worker_errors_without_traceback():
    from jobpilot.dashboard.background import EventBus, TaskQueue

    queue = TaskQueue(EventBus())
    try:
        def boom(task):
            raise ValueError("secret path /home/user/.env")

        task = queue.submit("tailor", 1, boom)
        deadline = time.time() + 3
        while task.status not in ("done", "error") and time.time() < deadline:
            time.sleep(0.02)
        assert task.status == "error"
        assert task.error.startswith("ValueError:")
        assert "Traceback" not in task.error
    finally:
        queue.shutdown()
