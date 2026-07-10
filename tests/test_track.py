from datetime import date, timedelta

import pytest

from jobpilot.track import report as rpt
from jobpilot.track import status as st


def _seed_app(conn, job_id=1, status="submitted", submitted_days_ago=None, company="Acme"):
    conn.execute(
        "INSERT OR IGNORE INTO jobs (id, source, external_id, company, title, url, ingested_at, "
        "sponsorship_status, track, fit_score, fit_reasoning) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, "greenhouse", f"x{job_id}", company, "Software Engineer",
         f"https://x/{job_id}", date.today().isoformat(), "sponsors", "swe", 85.0,
         "track=swe\nskill_match: 0.80 x 0.35 = 0.280\nmatched skills: python; sql"),
    )
    submitted_at = None
    if submitted_days_ago is not None:
        submitted_at = (date.today() - timedelta(days=submitted_days_ago)).isoformat()
    conn.execute(
        "INSERT INTO applications (job_id, status, submitted_at, last_updated) VALUES (?,?,?,?)",
        (job_id, status, submitted_at, date.today().isoformat()),
    )
    conn.commit()


# --- state machine -----------------------------------------------------------

def test_forward_transitions_allowed():
    assert st.can_transition(st.TAILORED, st.PREFILLED)
    assert st.can_transition(st.PREFILLED, st.SUBMITTED)
    assert st.can_transition(st.SUBMITTED, st.OA)
    assert st.can_transition(st.OA, st.ONSITE)
    assert st.can_transition(st.ONSITE, st.OFFER)


def test_nonsensical_transitions_rejected():
    """A drag-and-drop slip must not put an unsent application into 'offer'."""
    assert not st.can_transition(st.TAILORED, st.OFFER)
    assert not st.can_transition(st.TAILORED, st.ONSITE)
    assert not st.can_transition(st.OFFER, st.SUBMITTED)
    assert not st.can_transition(st.SUBMITTED, st.TAILORED)


def test_rejection_allowed_from_any_live_state():
    for state in (st.TAILORED, st.PREFILLED, st.SUBMITTED, st.OA, st.PHONE, st.ONSITE):
        assert st.can_transition(state, st.REJECTED)
        assert st.can_transition(state, st.GHOSTED)


def test_accepted_offer_cannot_be_dragged_to_rejected():
    assert not st.can_transition(st.OFFER, st.REJECTED)


def test_ghosted_can_wake_up():
    assert st.can_transition(st.GHOSTED, st.PHONE)


def test_unknown_status_rejected():
    assert not st.can_transition(st.SUBMITTED, "hired_immediately")


def test_transition_persists_and_sets_submitted_at(conn):
    _seed_app(conn, status=st.TAILORED)
    st.transition(conn, 1, st.SUBMITTED)
    row = conn.execute("SELECT status, submitted_at FROM applications WHERE job_id=1").fetchone()
    assert row["status"] == st.SUBMITTED and row["submitted_at"]


def test_transition_does_not_overwrite_original_submitted_at(conn):
    _seed_app(conn, status=st.SUBMITTED, submitted_days_ago=10)
    original = conn.execute("SELECT submitted_at FROM applications WHERE job_id=1").fetchone()[0]
    st.transition(conn, 1, st.OA)
    after = conn.execute("SELECT submitted_at FROM applications WHERE job_id=1").fetchone()[0]
    assert after == original


def test_invalid_transition_raises(conn):
    _seed_app(conn, status=st.TAILORED)
    with pytest.raises(st.InvalidTransition, match="cannot move"):
        st.transition(conn, 1, st.OFFER)


def test_transition_on_missing_application(conn):
    with pytest.raises(st.InvalidTransition, match="no application"):
        st.transition(conn, 42, st.SUBMITTED)


# --- follow-ups --------------------------------------------------------------

def test_follow_up_after_seven_days():
    old = (date.today() - timedelta(days=8)).isoformat()
    recent = (date.today() - timedelta(days=3)).isoformat()
    assert st.needs_follow_up(st.SUBMITTED, old)
    assert not st.needs_follow_up(st.SUBMITTED, recent)
    assert not st.needs_follow_up(st.OA, old)          # they responded; nothing to chase
    assert not st.needs_follow_up(st.SUBMITTED, None)


def test_board_groups_and_flags(conn):
    _seed_app(conn, 1, st.SUBMITTED, submitted_days_ago=10, company="Stale Inc")
    _seed_app(conn, 2, st.ONSITE, submitted_days_ago=20, company="Hot Corp")
    board = st.board(conn)
    assert len(board[st.SUBMITTED]) == 1 and board[st.SUBMITTED][0]["needs_follow_up"]
    assert len(board[st.ONSITE]) == 1 and not board[st.ONSITE][0]["needs_follow_up"]
    assert board[st.OFFER] == []
    assert board[st.SUBMITTED][0]["days_since_submitted"] == 10


# --- report ------------------------------------------------------------------

def test_parse_since():
    assert rpt.parse_since("7d") == date.today() - timedelta(days=7)
    assert rpt.parse_since("2w") == date.today() - timedelta(days=14)
    assert rpt.parse_since("1m") == date.today() - timedelta(days=30)
    with pytest.raises(ValueError):
        rpt.parse_since("soon")


def test_report_markdown_contents(conn):
    _seed_app(conn, 1, st.SUBMITTED, submitted_days_ago=9, company="Stale Inc")
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at, "
        "sponsorship_status, fit_score) VALUES (9,'greenhouse','y','Unapplied Co','SWE',"
        "'https://x/9',?, 'unknown', 88.0)", (date.today().isoformat(),)
    )
    conn.commit()

    data = rpt.gather(conn, rpt.parse_since("7d"))
    md = rpt.render_markdown(data)

    assert "# JobPilot digest" in md
    assert "Unapplied Co" in md            # top unapplied
    assert "Stale Inc" not in md.split("## Top unapplied")[1].split("##")[0]  # already applied
    assert "Follow up" in md and "Stale Inc" in md
    assert "Needs manual sponsorship review" in md  # 88 fit, unknown sponsorship
    assert "submitted: 1" in md


def test_report_excludes_no_sponsorship_from_top_jobs(conn):
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, ingested_at, "
        "sponsorship_status, fit_score) VALUES (5,'x','x','NoVisa Inc','SWE','https://x/5',?,"
        "'no_sponsorship', 99.0)", (date.today().isoformat(),)
    )
    conn.commit()
    data = rpt.gather(conn, rpt.parse_since("7d"))
    assert not any(j["company"] == "NoVisa Inc" for j in data["top_unapplied"])


def test_report_response_rate(conn):
    _seed_app(conn, 1, st.SUBMITTED, submitted_days_ago=3)
    _seed_app(conn, 2, st.OA, submitted_days_ago=5)
    _seed_app(conn, 3, st.REJECTED, submitted_days_ago=6)
    data = rpt.gather(conn, rpt.parse_since("7d"))
    assert data["submitted_4w"] == 3 and data["responded_4w"] == 2
    assert data["response_rate"] == 67


def test_report_html_is_self_contained(conn):
    data = rpt.gather(conn, rpt.parse_since("7d"))
    html = rpt.render_html(data)
    assert html.startswith("<!doctype html>")
    assert "cdn" not in html.lower() and "<script" not in html.lower()


def test_report_save(conn, tmp_path):
    data = rpt.gather(conn, rpt.parse_since("7d"))
    path = rpt.save(rpt.render_markdown(data), "md", reports_dir=tmp_path)
    assert path.exists() and path.suffix == ".md"
