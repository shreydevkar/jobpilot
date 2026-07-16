"""Weekly digest (PLAN.md §13). Markdown by default, HTML with --format html."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from jobpilot.track import status as st

PROJECT_ROOT = Path(__file__).resolve().parents[3]
REPORTS_DIR = PROJECT_ROOT / "logs" / "reports"
MISSING_KEYWORDS_LOG = PROJECT_ROOT / "logs" / "missing_keywords.jsonl"

TOP_MISSED_KEYWORDS = 20

_DURATION_RE = re.compile(r"^(\d+)([dwm])$")


def missed_keywords(since: date, log_path: Path | None = None) -> list[tuple[str, int]]:
    """Which JD keywords we most often couldn't cover (KEYWORD_TAILORING_SPEC §8).

    A term at the top of this list is either a skill worth learning, or one the
    user already has and forgot to put in resume_base.json. The tool can't tell
    which — that's the user's call, which is exactly why this is a report and not
    an automatic edit.
    """
    path = log_path or MISSING_KEYWORDS_LOG
    if not path.exists():
        return []

    counts: Counter[str] = Counter()
    since_iso = since.isoformat()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue  # a torn line shouldn't take down the digest
            if (entry.get("at") or "")[:10] < since_iso:
                continue
            counts.update(term for term in entry.get("missing", []) if isinstance(term, str))
    return counts.most_common(TOP_MISSED_KEYWORDS)


def parse_since(value: str) -> date:
    """'7d' / '2w' / '1m' -> the date that far back."""
    m = _DURATION_RE.match(value.strip().lower())
    if not m:
        raise ValueError(f"bad duration: {value!r} (try 7d, 2w, 1m)")
    n, unit = int(m.group(1)), m.group(2)
    days = {"d": n, "w": 7 * n, "m": 30 * n}[unit]
    return date.today() - timedelta(days=days)


def gather(conn: sqlite3.Connection, since: date) -> dict:
    since_iso = since.isoformat()
    four_weeks = (date.today() - timedelta(days=28)).isoformat()

    ingested = conn.execute(
        "SELECT source, COUNT(*) n FROM jobs WHERE ingested_at >= ? GROUP BY source ORDER BY n DESC",
        (since_iso,),
    ).fetchall()

    top_unapplied = conn.execute(
        """
        SELECT j.id, j.company, j.title, j.fit_score, j.sponsorship_status, j.fit_reasoning, j.url
        FROM jobs j
        WHERE COALESCE(j.dismissed,0) = 0
          AND COALESCE(j.sponsorship_status,'unknown') != 'no_sponsorship'
          AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id = j.id)
          AND j.fit_score IS NOT NULL
        ORDER BY j.fit_score DESC LIMIT 10
        """
    ).fetchall()

    by_status = conn.execute(
        "SELECT status, COUNT(*) n FROM applications GROUP BY status ORDER BY n DESC"
    ).fetchall()

    submitted_4w = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE submitted_at >= ?", (four_weeks,)
    ).fetchone()[0]
    placeholders = ",".join("?" * len(st.RESPONDED))
    responded_4w = conn.execute(
        f"SELECT COUNT(*) FROM applications WHERE submitted_at >= ? AND status IN ({placeholders})",
        (four_weeks, *st.RESPONDED),
    ).fetchone()[0]

    needs_review = conn.execute(
        "SELECT id, company, title, fit_score FROM jobs "
        "WHERE COALESCE(sponsorship_status,'unknown') = 'unknown' AND COALESCE(fit_score,0) >= 70 "
        "AND COALESCE(dismissed,0) = 0 ORDER BY fit_score DESC LIMIT 10"
    ).fetchall()

    stale = [
        dict(row)
        for row in conn.execute(
            "SELECT a.job_id, a.submitted_at, j.company, j.title FROM applications a "
            "JOIN jobs j ON j.id = a.job_id WHERE a.status = 'submitted'"
        ).fetchall()
        if st.needs_follow_up("submitted", row["submitted_at"])
    ]

    return {
        "since": since,
        "ingested": [dict(r) for r in ingested],
        "ingested_total": sum(r["n"] for r in ingested),
        "top_unapplied": [dict(r) for r in top_unapplied],
        "by_status": [dict(r) for r in by_status],
        "submitted_4w": submitted_4w,
        "responded_4w": responded_4w,
        "response_rate": round(100 * responded_4w / submitted_4w) if submitted_4w else None,
        "needs_review": [dict(r) for r in needs_review],
        "stale": stale,
        "missed_keywords": missed_keywords(since),
    }


def _one_line_reason(fit_reasoning: str | None) -> str:
    if not fit_reasoning:
        return ""
    for line in fit_reasoning.splitlines():
        if line.startswith("matched skills:"):
            return line
    for line in fit_reasoning.splitlines():
        if line.startswith("("):
            return line.strip("()")
    return ""


def render_markdown(data: dict) -> str:
    out: list[str] = [
        f"# JobPilot digest — {date.today():%b %d, %Y}",
        f"\n_Covering since {data['since']:%b %d}_\n",
        "## Jobs ingested",
    ]
    if data["ingested"]:
        out.append(f"\n**{data['ingested_total']}** new postings:\n")
        out.extend(f"- `{r['source']}`: {r['n']}" for r in data["ingested"])
    else:
        out.append("\nNothing new.")

    out.append("\n## Top unapplied jobs\n")
    if data["top_unapplied"]:
        out.append("| Fit | Company | Title | Sponsorship |")
        out.append("|----:|---------|-------|-------------|")
        for j in data["top_unapplied"]:
            out.append(
                f"| {j['fit_score']:.0f} | [{j['company']}]({j['url']}) | {j['title']} "
                f"| {j['sponsorship_status'] or 'unknown'} |"
            )
        for j in data["top_unapplied"][:3]:
            reason = _one_line_reason(j["fit_reasoning"])
            if reason:
                out.append(f"\n- **{j['company']}** — {reason}")
    else:
        out.append("No scored jobs yet. Run `jobpilot score`.")

    out.append("\n## Applications\n")
    if data["by_status"]:
        out.extend(f"- {r['status']}: {r['n']}" for r in data["by_status"])
    else:
        out.append("None yet.")

    rate = data["response_rate"]
    out.append(
        f"\n**Response rate (rolling 4wk)**: "
        + (f"{rate}% ({data['responded_4w']}/{data['submitted_4w']})" if rate is not None
           else "— (nothing submitted yet)")
    )

    if data["stale"]:
        out.append("\n## Follow up (>7 days, no response)\n")
        out.extend(f"- {s['company']} — {s['title']} (submitted {s['submitted_at'][:10]})" for s in data["stale"])

    if data.get("missed_keywords"):
        out.append("\n## Frequently missed keywords across your applications\n")
        out.append("_JD terms your resume didn't cover. If one is a skill you actually have, "
                   "add it to `data/resume_base.json` — it is never added for you._\n")
        out.extend(f"- **{term}** — missed in {n} job{'s' if n != 1 else ''}"
                   for term, n in data["missed_keywords"])

    if data["needs_review"]:
        out.append("\n## Needs manual sponsorship review\n")
        out.append("_High fit, but the posting never said whether it sponsors._\n")
        out.extend(f"- [{j['fit_score']:.0f}] {j['company']} — {j['title']}" for j in data["needs_review"])

    return "\n".join(out) + "\n"


def render_html(data: dict) -> str:
    """Minimal standalone HTML — no CDN, so it survives being emailed."""
    md = render_markdown(data)
    body: list[str] = []
    in_table = False
    for line in md.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if set("".join(cells)) <= set("-: "):
                continue
            if not in_table:
                body.append("<table><tbody>")
                in_table = True
            body.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            body.append("</tbody></table>")
            in_table = False

        if line.startswith("# "):
            body.append(f"<h1>{line[2:]}</h1>")
        elif line.startswith("## "):
            body.append(f"<h2>{line[3:]}</h2>")
        elif line.startswith("- "):
            body.append(f"<li>{line[2:]}</li>")
        elif line.strip():
            body.append(f"<p>{line}</p>")
    if in_table:
        body.append("</tbody></table>")

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>JobPilot digest</title><style>"
        "body{font:15px/1.6 -apple-system,Segoe UI,sans-serif;max-width:760px;margin:2rem auto;padding:0 1rem;color:#1e293b}"
        "h1{font-size:1.6rem}h2{font-size:1.15rem;margin-top:1.8rem;color:#475569}"
        "table{border-collapse:collapse;width:100%;margin:.5rem 0}"
        "td{border-bottom:1px solid #e2e8f0;padding:.4rem .6rem}"
        "li{margin:.2rem 0}a{color:#4f46e5}"
        "</style></head><body>" + "\n".join(body) + "</body></html>"
    )


def save(content: str, fmt: str, reports_dir: Path | None = None) -> Path:
    reports_dir = reports_dir or REPORTS_DIR
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"{date.today():%Y-%m-%d}.{'html' if fmt == 'html' else 'md'}"
    path.write_text(content, encoding="utf-8")
    return path
