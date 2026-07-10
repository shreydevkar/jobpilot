import json
from pathlib import Path

import pytest
from docx import Document

from conftest import echo_bullets

from jobpilot.llm import ClaudeCLI
from jobpilot.tailor import bullet_rewriter, pipeline, resume_builder

FIXTURES = Path(__file__).parent / "fixtures"
RESUME_PATH = FIXTURES / "resume_filled.json"
RESUME = json.loads(RESUME_PATH.read_text(encoding="utf-8"))

JOB = {"id": 1, "title": "Software Engineer, New Grad", "company": "Acme Corp",
       "description": "Python and SQL. Build services.", "sponsorship_status": "sponsors"}

REQS = {"must_have": [{"text": "Python", "category": "skill"}],
        "nice_to_have": [], "disqualifiers": [], "years_experience_required": 0}


@pytest.fixture
def seeded(conn):
    conn.execute(
        "INSERT INTO jobs (id, source, external_id, company, title, url, description, "
        "ingested_at, sponsorship_status, track, fit_score) "
        "VALUES (1,'greenhouse','x','Acme Corp','Software Engineer, New Grad','https://x/1',"
        "'Python and SQL. Build services.','2026-07-01','sponsors','swe',80.0)"
    )
    conn.execute("INSERT INTO requirements (job_id, kind, text, category) VALUES (1,'must_have','Python','skill')")
    conn.commit()
    return conn


def echo_cli():
    """A runner that returns the original bullet unchanged — always passes QC."""
    def runner(prompt, tier):
        if "Original bullet:" in prompt:
            return prompt.split("Original bullet:")[1].split("Return only")[0].strip()
        return "Dear Hiring Manager,\n\nI am excited about this role at Acme Corp.\n\nTest Candidate"
    return ClaudeCLI(runner=runner)


def fabricating_cli():
    def runner(prompt, tier):
        if "Original bullet:" in prompt:
            return "Deployed Kubernetes clusters and Terraform modules at massive scale worldwide"
        return "Dear Hiring Manager,\n\nHello.\n\nTest Candidate"
    return ClaudeCLI(runner=runner)


def test_builds_docx_with_expected_sections(tmp_path):
    out = resume_builder.build(RESUME, JOB, out_path=tmp_path / "r.docx")
    assert out.exists()
    doc = Document(out)
    text = "\n".join(p.text for p in doc.paragraphs)
    for section in ("EDUCATION", "EXPERIENCE", "PROJECTS", "SKILLS"):
        assert section in text
    assert "Test Candidate" in text
    assert "GridOS" in text
    # ATS parseability: no tables, no inline shapes.
    assert len(doc.tables) == 0


def test_build_refuses_placeholder_resume(tmp_path):
    skeleton = {"header": {"name": "X", "contact_line": "x@y.com"},
                "experience": [{"company": "C", "title": "T", "dates": "d",
                                "bullets": [{"id": "1", "text": "TODO: fill me in"}]}]}
    with pytest.raises(resume_builder.ResumeBuildError, match="placeholder"):
        resume_builder.build(skeleton, JOB, out_path=tmp_path / "r.docx")


def test_pipeline_rejects_placeholders_before_spending_cli_calls(seeded, tmp_path):
    """Fail fast: rewriting 'TODO: fill this in' would burn subscription quota."""
    skeleton_path = tmp_path / "skeleton.json"
    skeleton_path.write_text(json.dumps({
        "header": {"name": "X", "contact_line": "x@y.com"},
        "experience": [{"company": "C", "title": "T", "dates": "d",
                        "bullets": [{"id": "1", "text": "TODO: fill me in"}]}],
    }), encoding="utf-8")

    cli = echo_cli()
    with pytest.raises(resume_builder.ResumeBuildError, match="placeholder"):
        pipeline.run(seeded, 1, cli=cli, resume_path=skeleton_path, out_dir=tmp_path)
    assert cli.calls_made == 0


def test_pipeline_produces_files_and_application_row(seeded, tmp_path):
    result = pipeline.run(seeded, 1, cli=echo_cli(), resume_path=RESUME_PATH, out_dir=tmp_path)
    assert result.resume_path.exists()
    assert result.cover_letter_path and result.cover_letter_path.exists()
    assert result.bullets_rejected == 0
    assert result.strength.score > 0

    row = seeded.execute("SELECT * FROM applications WHERE job_id = 1").fetchone()
    assert row["status"] == "tailored"
    assert row["resume_path"] == str(result.resume_path)


def test_fabrications_are_rejected_and_originals_kept(seeded, tmp_path):
    """End-to-end: a lying model cannot get fabricated text into the docx."""
    result = pipeline.run(seeded, 1, cli=fabricating_cli(), resume_path=RESUME_PATH, out_dir=tmp_path)
    assert result.bullets_rewritten == 0
    assert result.bullets_rejected == 4
    assert any("kubernetes" in r.lower() for r in result.rejections)

    text = "\n".join(p.text for p in Document(result.resume_path).paragraphs)
    assert "Kubernetes" not in text and "Terraform" not in text
    assert "Built Excel models for solar and battery storage" in text  # original survived


def test_rerun_does_not_regress_submitted_application(seeded, tmp_path):
    pipeline.run(seeded, 1, cli=echo_cli(), resume_path=RESUME_PATH, out_dir=tmp_path)
    seeded.execute("UPDATE applications SET status = 'submitted' WHERE job_id = 1")
    seeded.commit()
    pipeline.run(seeded, 1, cli=echo_cli(), resume_path=RESUME_PATH, out_dir=tmp_path)
    status = seeded.execute("SELECT status FROM applications WHERE job_id = 1").fetchone()["status"]
    assert status == "submitted"


def test_dry_run_writes_nothing(seeded, tmp_path):
    out_dir = tmp_path / "out"   # tmp_path itself holds the fixture's test.db
    out_dir.mkdir()
    result = pipeline.run(seeded, 1, cli=echo_cli(), resume_path=RESUME_PATH,
                          out_dir=out_dir, dry_run=True)
    assert list(out_dir.iterdir()) == []
    assert seeded.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0
    assert result.strength.score > 0


def test_bullets_reorder_by_jd_relevance():
    # Mentions 'llm' only: gridos-2 (tagged llm) outranks gridos-1 (python/systems).
    reqs = {"must_have": [{"text": "Experience building with llm APIs", "category": "skill"}],
            "nice_to_have": [], "disqualifiers": []}
    entries, _ = bullet_rewriter.tailor_section(RESUME["projects"], "summary", reqs, echo_cli(), 1)
    assert entries[0]["bullets"][0]["id"] == "gridos-2"


def test_bullet_order_is_stable_when_relevance_ties():
    reqs = {"must_have": [{"text": "Python everywhere", "category": "skill"}],
            "nice_to_have": [], "disqualifiers": []}
    entries, _ = bullet_rewriter.tailor_section(RESUME["projects"], "summary", reqs, echo_cli(), 1)
    assert [b["id"] for b in entries[0]["bullets"]] == ["gridos-1", "gridos-2"]


@pytest.mark.parametrize("batch", [True, False])
def test_tailor_prompt_carries_injection_delimiters(batch):
    """Both prompt shapes must fence the untrusted JD (§11)."""
    seen = []

    def runner(prompt, tier):
        seen.append(prompt)
        return echo_bullets(prompt, tier)

    bullet_rewriter.tailor_resume(RESUME, JOB, REQS, ClaudeCLI(runner=runner), batch=batch)
    assert seen
    assert all("<<<JD_START>>>" in p and "<<<JD_END>>>" in p for p in seen)
