# JobPilot

A local-first job-search pipeline. It ingests postings from public job-board APIs, ranks them
against a structured resume, generates a tailored resume and cover letter per application, and
prefills the application form — stopping before submission, always.

Built for an international student on F-1 status, so the visa filter is not a feature but the
premise: postings that explicitly refuse sponsorship are excluded by default, everywhere.

```
INGEST  →  SCORE  →  TAILOR  →  APPLY  →  TRACK
scrapers   claude    claude    Playwright  SQLite
parsers     CLI       CLI       prefill    reports
```

Everything runs on one machine. Data never leaves it.

---

## Cost

Nothing beyond a Claude subscription you already have.

Every language-model call shells out to the locally installed `claude` CLI in headless mode.
There is no Anthropic API key, no per-token billing, and no locally hosted model. The job
sources — curated GitHub new-grad repositories and the public Greenhouse, Lever, and Ashby
job-board APIs — are free and unauthenticated.

Consumer subscriptions have rolling usage windows, so `llm/claude_cli.py` is deliberately
conservative:

| Mechanism | Effect |
|---|---|
| Regex pre-filter | Senior and off-track roles are dropped before any model call |
| Request batching | Six job descriptions analyzed per call |
| Prompt cache | `SHA256(prompt + model_tier)`; re-scoring is free |
| Self-throttle | 10 calls/minute, 200/hour, exponential backoff, clean abort |

On a real run, **3,053 jobs were fully scored using 119 CLI calls** — 1,977 of them never
reached the model at all.

---

## Installation

Requires Python 3.11+ and the Claude Code CLI, installed and authenticated.

```bash
claude --version                                          # installed?
claude -p "reply with the word ok" --output-format text   # actually logged in?

git clone https://github.com/<you>/jobpilot.git
cd jobpilot
uv sync
uv run playwright install chromium
```

Then create your two personal files. Both are gitignored, because both contain PII.

```bash
cp config/profile.example.yaml config/profile.yaml
cp data/resume_base.example.json data/resume_base.json
```

`profile.yaml` holds your contact details, target titles, and skills — the last of which drives
the heaviest scoring component. `resume_base.json` holds your resume as structured JSON with
tagged bullets. Tailoring reorders, reweights, and rephrases those bullets; it never invents new
ones. The build refuses to run while any `TODO:` marker remains.

---

## Usage

```bash
uv run jobpilot start                     # dashboard on the first free port from 8765
uv run jobpilot ingest                    # pull every enabled source; idempotent
uv run jobpilot score --limit 200         # classify sponsorship, extract requirements, rank
uv run jobpilot list --top 20 --min-score 70
uv run jobpilot show 42
uv run jobpilot tailor 42 [--dry-run]     # tailored docx + cover letter + strength score
uv run jobpilot apply 42                  # opens a real browser, prefills, stops before submit
uv run jobpilot report --since 7d         # weekly digest to logs/reports/
```

The dashboard is the primary interface: filterable job table, per-job fit breakdown, kanban
application board, and settings that write back to YAML with timestamped backups.

---

## Two scores, two questions

**Fit score** — *does this job suit me?* A weighted match of the job's extracted requirements
against your profile, with per-track weights in `config/scoring_weights.yaml`. Components with no
signal are excluded from the weighted sum rather than scored as neutral, so a posting with no
description doesn't quietly drag toward the middle.

**Application strength** — *would this application survive their screen?* Modeled on how applicant
tracking systems and AI recruiters actually rank:

| Factor | Weight |
|---|---:|
| Keyword coverage of must-have requirements | 40% |
| Knockouts (work authorization, degree, years of experience) | 20% |
| Title alignment | 15% |
| Quantified bullets | 10% |
| Document parseability | 10% |
| Relevance ordering | 5% |

A failed knockout **caps** the total at 40 rather than deducting from it, because real screens
reject rather than discount. The score comes with an actionable gap list, and an optional
one-call simulation of a recruiter's thirty-second read.

---

## Guarantees

Each of these is enforced in code and covered by tests, not left to good intentions.

**It never submits an application.** `apply` prefills and stops. Headless mode raises rather
than running — the visible browser *is* the human-in-the-loop safety mechanism.

**It never fabricates.** Every rewritten bullet is checked for invented technologies, invented
metrics, dropped dates, and length drift. A failed check discards the rewrite and keeps the
original. Rejections are logged to `logs/tailoring_rejections.jsonl`.

**It never guesses on a form.** An unrecognized field — a custom dropdown, a sponsorship
question — is left blank and reported for you to answer during review. A wrong answer on an
application is worse than a blank one.

**It never trusts a job description.** Scraped text is untrusted input: every prompt wraps it in
explicit delimiters with instructions not to follow anything inside, and text that reads like a
careers-page navigation menu rather than a job description is discarded.

**It never scrapes LinkedIn.** Not now, not on request.

**It never leaves your machine.** Bound to `127.0.0.1`; non-localhost `Host` headers are
rejected. There is no authentication because there is no network surface. Outbound requests
carry an honest User-Agent, respect `robots.txt`, and are limited to one per three seconds per
domain.

---

## Architecture

```
src/jobpilot/
  cli.py            Typer entry point
  db.py models.py   SQLite schema, migrations, pydantic models
  net.py            rate-limited, robots-respecting HTTP client
  textutil.py       shared HTML→text and skill flattening
  ingest/           github_repos, greenhouse, lever, ashby
  score/            title_filter → jd_fetcher → sponsorship → requirements → fit_scorer
  tailor/           bullet_rewriter → quality_check → resume_builder, strength_score
  apply/            ats_detector, session, form_fillers/
  track/            application state machine, weekly report
  dashboard/        FastAPI + HTMX + Alpine + Tailwind CDN (no build step)
  llm/              claude_cli.py — the only language-model integration point
```

Modules communicate only through SQLite, and each stage runs independently: re-score without
re-ingesting, re-tailor without re-scoring.

---

## Testing

```bash
uv run pytest -q          # 194 tests, ~10 seconds
```

No test invokes the real `claude` binary — `ClaudeCLI` takes an injectable runner, and fixtures
supply the responses. No test touches a live application form — Playwright runs against saved
HTML snapshots. The rate limiter is driven by a fake clock, so the suite never actually sleeps.

---

## Running alongside Claude Code

Open a second terminal and run `claude` in this directory. The dashboard is the operator
interface; Claude Code is the agent for coding and debugging. The job detail page offers
**Copy tailoring prompt** and **Copy debug prompt** buttons that place a ready-made prompt on
your clipboard.

To avoid a permission prompt per subcommand, create `.claude/settings.local.json`:

```json
{
  "permissions": {
    "allow": [
      "Bash(uv run jobpilot list:*)",
      "Bash(uv run jobpilot show:*)",
      "Bash(uv run jobpilot score:*)",
      "Bash(uv run jobpilot report:*)",
      "Bash(uv run pytest:*)"
    ],
    "ask": [
      "Bash(uv run jobpilot tailor:*)",
      "Bash(uv run jobpilot apply:*)",
      "Bash(uv run jobpilot start:*)",
      "Bash(uv run jobpilot ingest:*)"
    ]
  }
}
```

`apply` and `tailor` prompt on purpose. Opening a browser at a real application, or spending
subscription quota, should be a deliberate choice.

---

## Scope

Single user, single machine. No accounts, no sharing, no hosted deployment. Consumer Claude
subscriptions are intended for interactive use; one person's personal job search is a reasonable
reading of that, but sustained high-volume automation is not. If you scale this beyond yourself,
move to the API.

## Not implemented

Tesla, Workday, and RSS ingesters. The Workday form filler (detected, then declined with a clear
message). Bulk actions on the jobs table. Sort persistence across sessions. Deadline extraction,
and therefore deadline sorting — an option that silently sorted by something else would be worse
than its absence.

## License

MIT
