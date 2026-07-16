"""Phase 5 orchestration (PLAN.md §12).

The one thing this module must never do is submit an application. It prefills,
then hands control to the human and waits for them to confirm they submitted.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlparse

from jobpilot import db
from jobpilot.apply import ats_detector, questions
from jobpilot.apply import dropdowns as dropdown_filler
from jobpilot.apply.form_fillers import FillReport, get_filler
from jobpilot.apply.form_fillers.base import FILL_TIMEOUT_MS
from jobpilot.config import load_voice
from jobpilot.llm import ClaudeCLI
from jobpilot.tailor import answers as answers_mod
from jobpilot.tailor import resume_builder

TAILORED_STATUSES = ("tailored", "prefilled", "submitted", "oa", "phone", "onsite", "offer")


class ApplyError(RuntimeError):
    pass


@dataclass
class PrefillContext:
    job: dict
    resume_path: Path
    cover_letter: str | None
    ats: str
    resume: dict = field(default_factory=dict)
    voice: dict = field(default_factory=dict)
    answers: dict[str, str] = field(default_factory=dict)
    company_answers: dict[str, str] = field(default_factory=dict)


def prepare(conn: sqlite3.Connection, job_id: int) -> PrefillContext:
    """Validate preconditions before we open a browser."""
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ApplyError(f"no job with id {job_id}")
    job = dict(row)

    ats = ats_detector.detect(job["url"])
    if ats not in ats_detector.SUPPORTED:
        raise ApplyError(
            f"unsupported ATS for {job['url']} (detected: {ats}). "
            "Apply manually, then use `jobpilot` to mark it applied."
        )

    app_row = conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
    if app_row is None or app_row["status"] not in TAILORED_STATUSES:
        raise ApplyError(f"job {job_id} has no tailored resume yet — run `jobpilot tailor {job_id}` first")

    resume_path = Path(app_row["resume_path"] or "")
    if not resume_path.exists():
        raise ApplyError(f"tailored resume missing from disk: {resume_path}")

    cover_letter = None
    cl_path = app_row["cover_letter_path"]
    if cl_path and Path(cl_path).exists():
        cover_letter = Path(cl_path).read_text(encoding="utf-8")

    return PrefillContext(
        job=job,
        resume_path=resume_path,
        cover_letter=cover_letter,
        ats=ats,
        resume=resume_builder.load_base(),
        voice=load_voice(),
        answers=answers_mod.load(job),
        company_answers=answers_mod.load_company(job),
    )


DUPLICATE_RATIO = 0.75
FORM_MOUNT_TIMEOUT_MS = 15_000
HYDRATION_SETTLE_MS = 600
EMBED_IFRAME_TIMEOUT_MS = 8_000
GREENHOUSE_EMBED_IFRAME = "iframe#grnhse_iframe"


def _enter_embedded_form(page) -> bool:
    """Greenhouse boards on a company's own domain (detected via gh_jid) host
    the real application form inside an iframe. Selectors cannot cross frame
    boundaries, so navigate the tab to the iframe's own URL and fill the
    hosted form directly. Returns True if we navigated."""
    try:
        frame_el = page.wait_for_selector(GREENHOUSE_EMBED_IFRAME,
                                          timeout=EMBED_IFRAME_TIMEOUT_MS, state="attached")
    except Exception:
        return False  # no embed iframe — the form, if any, is in the page itself
    src = frame_el.get_attribute("src") if frame_el else None
    if not src:
        return False
    page.goto(src, wait_until="domcontentloaded")
    return True


def _await_form(page) -> None:
    """Wait for the form to HYDRATE, not merely to exist.

    Measured on job-boards.greenhouse.io: inputs attach ~45ms after
    domcontentloaded, then React re-renders around 500ms and throws away any
    value written before that — silently, and detaching the element handles.
    Waiting only for 'attached' lands us squarely inside that window.
    """
    for wait in (
        lambda: page.wait_for_load_state("load", timeout=FORM_MOUNT_TIMEOUT_MS),
        lambda: page.wait_for_selector("form input, form textarea, input[type='file']",
                                       timeout=FORM_MOUNT_TIMEOUT_MS, state="visible"),
    ):
        try:
            wait()
        except Exception:
            pass  # unusual DOM or a form with no visible inputs; the settle still applies
    page.wait_for_timeout(HYDRATION_SETTLE_MS)


def _fill_textarea(element, text: str) -> bool:
    try:
        element.fill(text, timeout=FILL_TIMEOUT_MS)
        return True
    except Exception:
        return False


def _is_duplicate(text: str, already: list[str]) -> bool:
    """Two questions grounded in the same voice.yaml can converge on one essay.

    Pasting it into both boxes reads worse than leaving one blank, and it tells
    the reviewer the model ignored the question.
    """
    candidate = " ".join(text.lower().split())
    return any(
        SequenceMatcher(None, candidate, " ".join(prior.lower().split())).ratio() > DUPLICATE_RATIO
        for prior in already
    )


def answer_open_questions(
    page,
    ctx: PrefillContext,
    report: FillReport,
    cli: ClaudeCLI | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[answers_mod.Answer], list[answers_mod.Answer]]:
    """Fill the free-text boxes the filler leaves blank.

    An answer already saved on disk wins over the model — that file is where the
    user's edits live. Only genuinely new questions cost a CLI call.

    Returns (everything filled, only the newly drafted ones).
    """
    found = questions.extract(page)
    if not found:
        return [], []

    # Resolve every question against what we already have. Whatever is left goes
    # to the model in ONE call — a per-question call costs ~35s each.
    resolved: dict[str, str] = {}
    sources: dict[str, str] = {}
    for question in found:
        key = answers_mod.normalize_question(question.text)
        if key in ctx.answers:
            resolved[key], sources[key] = ctx.answers[key], "your saved answer"
        elif key in ctx.company_answers:
            resolved[key], sources[key] = ctx.company_answers[key], f"reused from {ctx.job['company']}"

    drafted: list[answers_mod.Answer] = []
    pending = [q for q in found if answers_mod.normalize_question(q.text) not in resolved]
    if pending and cli is not None:
        if on_progress:
            on_progress(f"drafting {len(pending)} answer(s) in one call")
        try:
            drafted = answers_mod.generate_many(
                [q.text for q in pending], ctx.job, ctx.resume, ctx.voice, cli)
        except answers_mod.AnswerError as exc:
            for question in pending:
                report.skipped.append(f"{question.text[:60]} ({exc})")
        for answer in drafted:
            key = answers_mod.normalize_question(answer.question)
            resolved[key], sources[key] = answer.text, "drafted"

    filled: list[answers_mod.Answer] = []
    placed: list[str] = []
    for question in found:
        key = answers_mod.normalize_question(question.text)
        text = resolved.get(key)
        if text is None:
            continue  # no cli, or generation failed; the unhandled scan reports it

        if _is_duplicate(text, placed):
            report.skipped.append(
                f"{question.text[:60]} (answer duplicated an earlier one — left blank)")
            continue
        if not _fill_textarea(question.element, text):
            report.skipped.append(f"{question.text[:60]} (could not fill)")
            continue

        placed.append(text)
        filled.append(answers_mod.Answer(question=question.text, clean=text, text=text))
        report.answered.append(f"{question.text[:60]} [{sources[key]}]")
        if answers_mod.MARKER in text:
            report.unverified.append(question.text[:60])

    return filled, drafted


def prefill_page(
    page,
    ctx: PrefillContext,
    profile: dict,
    cli: ClaudeCLI | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> FillReport:
    """Navigate and fill. Never clicks anything that could submit."""
    filler = get_filler(ctx.job["url"])
    if filler is None:
        raise ApplyError(f"no form filler for {ctx.ats}")

    page.goto(ctx.job["url"], wait_until="domcontentloaded")
    # Greenhouse on a vanity domain: the form is inside Greenhouse's iframe,
    # not the page we landed on. Hosted boards skip this (no embed iframe).
    if ctx.ats == ats_detector.GREENHOUSE and "greenhouse.io" not in urlparse(ctx.job["url"]).netloc:
        _enter_embedded_form(page)
    _await_form(page)

    report = filler.fill(page, profile, ctx.resume_path, ctx.cover_letter, scan_unhandled=False)

    # Sponsorship, relocation, EEO. Answers come from profile.yaml or not at all.
    dropdowns = dropdown_filler.fill_all(page, profile)
    report.answered.extend(dropdowns.answered)
    report.skipped.extend(dropdowns.skipped)

    filled, drafted = answer_open_questions(page, ctx, report, cli=cli, on_progress=on_progress)
    if drafted:
        # Only rewrite the file when we drafted something new, so a re-run of
        # `apply` never clobbers the user's edits.
        report.answers_path = answers_mod.save(ctx.job, filled)
        report.promoted = answers_mod.promote_to_company(ctx.job, drafted)

    # Scan once, after answers are in place, so we don't flag what we just filled.
    report.skipped.extend(filler.unhandled_questions(page))
    return report


def mark_prefilled(conn: sqlite3.Connection, job_id: int) -> None:
    conn.execute(
        "UPDATE applications SET status = 'prefilled', last_updated = ? "
        "WHERE job_id = ? AND status = 'tailored'",
        (db.utcnow(), job_id),
    )
    conn.commit()


def mark_submitted(conn: sqlite3.Connection, job_id: int) -> None:
    """Called ONLY after the human confirms they clicked submit themselves."""
    now = db.utcnow()
    conn.execute(
        "UPDATE applications SET status = 'submitted', submitted_at = ?, last_updated = ? WHERE job_id = ?",
        (now, now, job_id),
    )
    conn.commit()
