"""Typer CLI entry point: `jobpilot ingest|list|show|...` (PLAN.md §6)."""

from __future__ import annotations

import sys

import typer
from rich.console import Console
from rich.table import Table

if sys.platform == "win32":
    # Legacy Windows consoles default to cp1252, which crashes on job titles
    # containing non-Latin characters. Degrade those to '?' instead of dying.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

app = typer.Typer(help="JobPilot — personal job-search tool.", no_args_is_help=True)
console = Console()

# Default filter (PLAN.md §2): exclude jobs that explicitly refuse sponsorship.
_SPONSORSHIP_FILTER = "(sponsorship_status IS NULL OR sponsorship_status != 'no_sponsorship')"


@app.command()
def ingest(
    source: str = typer.Option(None, help="Comma-separated source names; default: every enabled source in sources.yaml"),
    since: str = typer.Option(None, help="Only fetch postings newer than e.g. '2d' (source-dependent)"),
) -> None:
    """Pull postings from the given sources into jobs.db. Idempotent."""
    from jobpilot import db
    from jobpilot.config import load_sources
    from jobpilot.ingest import get_ingesters

    conn = db.init()
    ingesters = get_ingesters(load_sources())
    requested = [s.strip() for s in source.split(",") if s.strip()] if source else list(ingesters)

    exit_code = 0
    for name in requested:
        ingester = ingesters.get(name)
        if ingester is None:
            console.print(f"[yellow]{name}[/]: not enabled or not implemented yet, skipping")
            continue
        try:
            result = ingester.ingest(conn)
        finally:
            ingester.close()
        console.print(
            f"[green]{name}[/]: {result.new} new, {result.updated} updated, {result.skipped} skipped"
        )
        for err in result.errors:
            console.print(f"  [red]error[/] {err}")
            exit_code = 1
    conn.close()
    raise typer.Exit(exit_code)


@app.command("list")
def list_jobs(
    top: int = typer.Option(20, help="Max rows to show"),
    min_score: float = typer.Option(None, help="Only jobs with fit_score >= this"),
    track: str = typer.Option(None, help="Filter by track: swe|ds|finance"),
) -> None:
    """Show jobs, best-scored first (unscored jobs sort by posted date)."""
    from jobpilot import db

    conn = db.connect()
    where = [_SPONSORSHIP_FILTER]
    params: list = []
    if min_score is not None:
        where.append("fit_score >= ?")
        params.append(min_score)
    if track:
        where.append("track = ?")
        params.append(track)
    rows = conn.execute(
        f"""
        SELECT id, company, title, location, sponsorship_status, fit_score, posted_at
        FROM jobs WHERE {' AND '.join(where)}
        ORDER BY fit_score IS NULL, fit_score DESC, posted_at DESC, id DESC
        LIMIT ?
        """,
        (*params, top),
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    conn.close()

    table = Table(title=f"JobPilot — {len(rows)} of {total} jobs")
    for col in ("ID", "Company", "Title", "Location", "Sponsorship", "Score", "Posted"):
        table.add_column(col)
    for r in rows:
        table.add_row(
            str(r["id"]),
            r["company"],
            r["title"],
            (r["location"] or "")[:40],
            r["sponsorship_status"] or "-",
            f"{r['fit_score']:.0f}" if r["fit_score"] is not None else "-",
            r["posted_at"] or "-",
        )
    console.print(table)


@app.command()
def show(job_id: int) -> None:
    """Print one job with full details and score breakdown."""
    from jobpilot import db

    conn = db.connect()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    conn.close()
    if row is None:
        console.print(f"[red]No job with id {job_id}[/]")
        raise typer.Exit(1)
    for key in row.keys():
        if key == "description":
            continue
        console.print(f"[bold]{key}[/]: {row[key]}")
    if row["description"]:
        console.print("\n[bold]description[/]:")
        console.print(row["description"][:2000])


def _not_yet(phase: int) -> None:
    console.print(f"[yellow]Not implemented yet — arrives in Phase {phase} (see PLAN.md §15).[/]")
    raise typer.Exit(1)


@app.command()
def score(
    rescore_all: bool = typer.Option(False, "--rescore-all", help="Re-score jobs that already have a fit_score"),
    track: str = typer.Option(None, help="Only score jobs already routed to this track"),
    limit: int = typer.Option(50, help="Max jobs per run — keeps claude CLI usage within the §10.1 throttle"),
    no_fetch: bool = typer.Option(False, "--no-fetch", help="Skip fetching missing job descriptions"),
    batch_size: int = typer.Option(0, help="JDs packed per claude CLI call (0 = module default)"),
    reanalyze: bool = typer.Option(False, "--reanalyze", help="Re-ask the model even for already-analyzed jobs (costs quota)"),
    quiet: bool = typer.Option(False, "--quiet", help="Suppress per-job progress lines"),
) -> None:
    """Fetch JDs, classify sponsorship, extract requirements, compute fit scores.

    Re-scoring reuses stored requirements: changing skills or weights costs zero
    CLI calls. Pass --reanalyze only when the extraction prompts themselves change.
    """
    from jobpilot import db
    from jobpilot.score import batch_analyzer, pipeline

    batch_size = batch_size or batch_analyzer.DEFAULT_BATCH_SIZE
    conn = db.init()
    console.print(f"Scoring up to {limit} jobs (claude CLI throttled to 10/min, 200/hr)...")

    def progress(i: int, total: int, label: str) -> None:
        console.print(f"  [{i}/{total}] {label}")

    stats = pipeline.run(
        conn,
        limit=limit,
        rescore_all=rescore_all,
        track=track,
        fetch_jds=not no_fetch,
        batch_size=batch_size,
        reanalyze=reanalyze,
        on_progress=None if quiet else progress,
    )
    conn.close()
    console.print(
        f"[green]scored {stats.scored}[/] | excluded {stats.excluded} | "
        f"reused stored analysis {stats.reused} | "
        f"JDs fetched {stats.jd_fetched}, missing {stats.jd_missing} | "
        f"claude CLI calls {stats.cli_calls}"
    )
    for err in stats.errors:
        console.print(f"  [red]error[/] {err}")
    if stats.aborted:
        console.print(f"[yellow]{stats.aborted}[/]")
        raise typer.Exit(2)


@app.command()
def start(
    port: int = typer.Option(None, help="Port to bind; default: first free port from 8765"),
    no_browser: bool = typer.Option(False, "--no-browser", help="Don't open a browser window"),
    no_scheduler: bool = typer.Option(False, "--no-scheduler", help="Don't run periodic ingest+score"),
) -> None:
    """Launch the local dashboard (127.0.0.1 only)."""
    from jobpilot import db
    from jobpilot.dashboard.launcher import serve

    db.init().close()  # ensure schema + migrations before serving
    serve(port=port, open_browser=not no_browser, scheduler=not no_scheduler)


@app.command()
def tailor(
    job_id: int,
    dry_run: bool = typer.Option(False, "--dry-run", help="Score strength, write no files"),
    no_cover_letter: bool = typer.Option(False, "--no-cover-letter"),
) -> None:
    """Generate a tailored resume (and cover letter) for a job."""
    from jobpilot import db
    from jobpilot.tailor import pipeline
    from jobpilot.tailor.resume_builder import ResumeBuildError

    conn = db.init()
    if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
        console.print(f"[red]No job with id {job_id}[/]")
        raise typer.Exit(1)

    try:
        result = pipeline.run(
            conn, job_id, dry_run=dry_run, write_cover_letter=not no_cover_letter,
            on_progress=lambda msg: console.print(f"  {msg}…"),
        )
    except ResumeBuildError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)
    finally:
        conn.close()

    s = result.strength
    console.print(f"\n[bold]Application strength: {s.score:.0f}/100[/]"
                  + (" [red](capped by knockout)[/]" if s.capped_by_knockout else ""))
    for gap in s.gaps:
        console.print(f"  [yellow]gap[/] {gap}")
    console.print(f"\nbullets rewritten: {result.bullets_rewritten}, kept original: {result.bullets_rejected}")
    for rejection in result.rejections:
        console.print(f"  [dim]rejected {rejection}[/]")
    if result.bullets_dropped:
        console.print(f"  [dim]dropped to fit one page: {', '.join(result.bullets_dropped)}[/]")

    coverage = result.coverage or {}
    if coverage.get("weighted_max"):
        from jobpilot.tailor import keyword_coverage

        # Two numbers, because they answer different questions: must-have coverage
        # is what the gate decides on, overall is how much of the JD's whole
        # keyword surface the resume speaks to.
        color = {"good": "green", "low": "yellow", "poor": "red"}[keyword_coverage.gate_band(coverage)]
        required_pct = coverage.get("must_have_score", 0.0) * 100
        console.print(f"\n[{color}]required-keyword coverage: {required_pct:.0f}%[/]"
                      f" [dim](overall {coverage['score'] * 100:.0f}%)[/]")
        missed = keyword_coverage.all_missed(coverage)
        if missed:
            console.print(f"  [dim]missing: {', '.join(missed[:8])}[/]")

    if result.status == "poor_fit_keyword":
        console.print("\n[red]No resume written.[/] Coverage is below 50% — this job likely isn't "
                      "a match, and tailoring can't close the gap without inventing skills.")
        return

    if not dry_run:
        console.print(f"\n[green]resume[/] {result.resume_path}")
        if result.cover_letter_path:
            console.print(f"[green]cover letter[/] {result.cover_letter_path}")


@app.command()
def autopilot(
    top: int = typer.Option(5, "--top", help="How many unapplied jobs to tailor"),
    min_score: float = typer.Option(70.0, "--min-score", help="Skip jobs below this fit score"),
    include_unknown: bool = typer.Option(True, help="Include sponsorship='unknown' jobs"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be tailored, call nothing"),
) -> None:
    """Tailor the top unapplied jobs in one go, so a resume is waiting when you open them.

    Prefill stays manual: the headed browser is the human-review safety net (§19).
    """
    from jobpilot import db
    from jobpilot.llm import QuotaExhausted
    from jobpilot.llm.claude_cli import ClaudeCLI
    from jobpilot.tailor import pipeline
    from jobpilot.tailor.resume_builder import ResumeBuildError

    statuses = ("sponsors", "unknown") if include_unknown else ("sponsors",)
    conn = db.init()
    rows = conn.execute(
        f"""SELECT j.id, j.company, j.title, j.fit_score
              FROM jobs j
         LEFT JOIN applications a ON a.job_id = j.id
             WHERE a.id IS NULL
               AND j.fit_score >= ?
               AND j.sponsorship_status IN ({','.join('?' * len(statuses))})
          ORDER BY j.fit_score DESC
             LIMIT ?""",
        (min_score, *statuses, top),
    ).fetchall()

    if not rows:
        console.print("[yellow]Nothing to tailor — no unapplied jobs above that score.[/]")
        conn.close()
        return

    console.print(f"[bold]{len(rows)} job(s) to tailor[/]  (sponsorship: {', '.join(statuses)})\n")
    for row in rows:
        console.print(f"  {row['fit_score']:>5.1f}  {row['company']} — {row['title'][:52]}")

    if dry_run:
        console.print("\n[dim]--dry-run: no CLI calls made[/]")
        conn.close()
        return

    # ONE client across every job: a fresh ClaudeCLI per job would reset the
    # per-minute and per-hour windows and defeat the §10.1 throttle entirely.
    client = ClaudeCLI(conn=conn)
    tailored, failed, skipped = 0, 0, 0

    for row in rows:
        console.print(f"\n[bold]{row['company']}[/] — {row['title'][:60]}")
        try:
            result = pipeline.run(
                conn, row["id"], cli=client,
                on_progress=lambda msg: console.print(f"  {msg}…"),
            )
        except QuotaExhausted as exc:
            console.print(f"\n[red]{exc}[/]")
            console.print(f"[yellow]Stopped after {tailored} job(s). Re-run later — cached work is skipped.[/]")
            break
        except ResumeBuildError as exc:
            console.print(f"  [red]{exc}[/]")
            failed += 1
            continue
        if not result.written:
            skipped += 1
            console.print(f"  [yellow]skipped[/] keyword coverage "
                          f"{result.coverage['score'] * 100:.0f}% (< 50%) — no resume written")
            continue
        tailored += 1
        console.print(f"  [green]strength {result.strength.score:.0f}/100[/]  {result.resume_path.name}"
                      + (f"  [yellow](coverage {result.coverage['score'] * 100:.0f}%)[/]"
                         if result.status == "tailored_low_coverage" else ""))

    conn.close()
    console.print(f"\n[bold]Done.[/] tailored {tailored}, skipped (low keyword coverage) {skipped}, "
                  f"failed {failed}, claude calls used: {client.calls_made}")


@app.command()
def apply(
    job_id: int,
    no_answers: bool = typer.Option(False, "--no-answers", help="Leave open-ended questions blank"),
) -> None:
    """Open the application in a real browser, prefill it, and stop before submit."""
    from jobpilot import db
    from jobpilot.apply import pipeline
    from jobpilot.apply.session import browser_page
    from jobpilot.config import load_profile
    from jobpilot.llm import ClaudeCLI

    conn = db.init()
    try:
        ctx = pipeline.prepare(conn, job_id)
    except pipeline.ApplyError as exc:
        console.print(f"[red]{exc}[/]")
        conn.close()
        raise typer.Exit(1)

    profile = load_profile()
    console.print(f"Opening {ctx.ats} application for [bold]{ctx.job['company']}[/] — {ctx.job['title']}")

    cli_client = None if no_answers else ClaudeCLI(conn=conn)

    with browser_page() as page:
        report = pipeline.prefill_page(
            page, ctx, profile, cli=cli_client,
            on_progress=lambda msg: console.print(f"  {msg}…"),
        )
        pipeline.mark_prefilled(conn, job_id)

        console.print(f"\n[green]✓ Form prefilled.[/] Review in the browser.")
        if report.filled or report.uploaded:
            console.print(f"  filled: {', '.join(report.filled + report.uploaded)}")
        for item in report.answered:
            console.print(f"  [green]answered[/] {item}")
        for item in report.skipped:
            console.print(f"  [yellow]left blank[/] {item}")

        if report.answers_path:
            console.print(f"\n[green]answers[/] {report.answers_path}")
            console.print("  [dim]edit that file and re-run to prefill your own wording[/]")

        if report.unverified:
            console.print(
                f"\n[red]⚠ {len(report.unverified)} answer(s) contain unverified claims[/] "
                f"— marked [bold]{pipeline.answers_mod.MARKER}[/] in the form text:"
            )
            for item in report.unverified:
                console.print(f"  [red]•[/] {item}")
            console.print("  [yellow]Check each claim, then delete the marker before you submit.[/]")

        console.print(
            "\n[bold]JobPilot never submits for you.[/]\n"
            "Press ENTER after you submit to mark this application as sent.\n"
            "Press Ctrl+C to cancel."
        )
        try:
            input()
        except KeyboardInterrupt:
            console.print("\n[yellow]Cancelled — left as prefilled.[/]")
            conn.close()
            raise typer.Exit(130)

    pipeline.mark_submitted(conn, job_id)
    conn.close()
    console.print("[green]Marked as submitted.[/]")


@app.command()
def report(
    since: str = typer.Option("7d", help="Window for 'ingested this period', e.g. 7d, 2w, 1m"),
    format: str = typer.Option("md", help="md | html"),
    stdout: bool = typer.Option(False, "--stdout", help="Print instead of writing a file"),
) -> None:
    """Weekly digest: new jobs, top matches, application funnel, follow-ups."""
    from jobpilot import db
    from jobpilot.track import report as rpt

    if format not in ("md", "html"):
        console.print("[red]--format must be md or html[/]")
        raise typer.Exit(1)
    try:
        since_date = rpt.parse_since(since)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1)

    conn = db.connect()
    data = rpt.gather(conn, since_date)
    conn.close()

    content = rpt.render_html(data) if format == "html" else rpt.render_markdown(data)
    if stdout:
        console.print(content)
        return
    path = rpt.save(content, format)
    console.print(f"[green]wrote[/] {path}")


if __name__ == "__main__":
    app()
