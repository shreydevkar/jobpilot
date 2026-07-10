"""Ingest new-grad job listings from curated GitHub repos.

These repos (vanshb03/New-Grad-2027, SimplifyJobs/New-Grad-Positions) publish a
README with one or more markdown tables of postings. Formats vary slightly:
markdown links vs raw HTML anchors, "Age" columns ("5d") vs "Date Posted"
("Sep 25"), continuation rows ("↳" = same company as the row above), and
closed roles marked with a lock emoji. The parser is deliberately tolerant —
a row that can't be parsed is skipped, never fatal.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from jobpilot import db
from jobpilot.ingest.base import Ingester, IngestResult
from jobpilot.models import Job

RAW_URL = "https://raw.githubusercontent.com/{repo}/{branch}/README.md"
BRANCHES_TO_TRY = ("main", "dev", "master")

CLOSED_MARKERS = ("🔒", "🚫")
CONTINUATION_MARKERS = ("↳", "└", "&#8627;")
# SimplifyJobs legend: 🛂 = does NOT offer sponsorship, 🇺🇸 = requires U.S.
# citizenship. Both are hard no-gos on F-1 — tag at ingest time (PLAN.md §2).
NO_SPONSORSHIP_MARKERS = ("🛂", "🇺🇸")
DEGREE_MARKER = "🎓"  # requires advanced degree; stripped from titles, kept as text

_MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^\s)]+)\)")
_HREF = re.compile(r"href=[\"'](https?://[^\"']+)[\"']")
_TAG = re.compile(r"<[^>]+>")
_AGE = re.compile(r"^(\d+)\s*(h|hr|d|w|mo)\b", re.IGNORECASE)
_MONTH_DAY = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})\b",
    re.IGNORECASE,
)
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
)}

# Links that point at the aggregator itself rather than the employer's ATS.
_AGGREGATOR_HOSTS = ("simplify.jobs", "github.com")


def _clean_cell(cell: str) -> str:
    """Cell -> plain text: drop links, HTML tags, bold markers, emoji noise."""
    text = _MD_LINK.sub(lambda m: m.group(1), cell)
    text = _TAG.sub(" ", text)
    text = text.replace("**", "").replace("*", "")
    return " ".join(text.split()).strip()


def _extract_urls(cell: str) -> list[str]:
    return [u for _, u in _MD_LINK.findall(cell)] + _HREF.findall(cell)


def _pick_apply_url(urls: list[str]) -> str | None:
    """Prefer the employer's ATS link over aggregator links."""
    for url in urls:
        host = urlparse(url).netloc.lower()
        if not any(host == a or host.endswith("." + a) for a in _AGGREGATOR_HOSTS):
            return url
    return urls[0] if urls else None


def _parse_posted(cell: str, now: datetime | None = None) -> str | None:
    """Parse an 'Age' value ("5d", "2mo") or a "Sep 25" date into ISO8601."""
    now = now or datetime.now(timezone.utc)
    text = _clean_cell(cell)
    m = _AGE.match(text)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = {"h": timedelta(hours=n), "hr": timedelta(hours=n),
                 "d": timedelta(days=n), "w": timedelta(weeks=n),
                 "mo": timedelta(days=30 * n)}[unit]
        return (now - delta).strftime("%Y-%m-%d")
    m = _MONTH_DAY.search(text)
    if m:
        month, day = _MONTHS[m.group(1).lower()[:3]], int(m.group(2))
        try:
            candidate = datetime(now.year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
        if candidate > now:  # "Dec 20" seen in January means last year
            candidate = candidate.replace(year=now.year - 1)
        return candidate.strftime("%Y-%m-%d")
    return None


def _external_id(url: str | None, company: str, title: str, location: str) -> str:
    """Stable id: canonical apply URL if present, else a content hash."""
    if url:
        p = urlparse(url)
        return f"{p.netloc}{p.path}".rstrip("/").lower()
    digest = hashlib.sha256(f"{company}|{title}|{location}".lower().encode()).hexdigest()
    return f"hash:{digest[:24]}"


def parse_readme(markdown: str, now: datetime | None = None) -> list[dict]:
    """Extract job rows from every listing table in a README.

    Returns dicts with: company, title, location, url, posted_at, remote.
    """
    jobs: list[dict] = []
    columns: dict[str, int] | None = None
    last_company = ""

    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            columns = None
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]

        lowered = [_clean_cell(c).lower() for c in cells]
        if "company" in lowered and any("role" in c or "title" in c or "position" in c for c in lowered):
            columns = {}
            for i, header in enumerate(lowered):
                if header == "company":
                    columns["company"] = i
                elif "role" in header or "title" in header or "position" in header:
                    columns["title"] = i
                elif "location" in header:
                    columns["location"] = i
                elif "application" in header or "apply" in header or "link" in header:
                    columns["link"] = i
                elif "age" in header or "date" in header or "posted" in header:
                    columns["posted"] = i
            last_company = ""
            continue
        if columns is None or set(stripped) <= {"|", "-", ":", " "}:
            continue  # not inside a table, or the |---|---| separator row

        try:
            company_cell = cells[columns["company"]]
            title_cell = cells[columns["title"]]
        except (KeyError, IndexError):
            continue

        company = _clean_cell(company_cell)
        if not company or any(m in company_cell for m in CONTINUATION_MARKERS):
            company = last_company
        if not company:
            continue
        last_company = company

        sponsorship_status = None
        if any(m in title_cell for m in NO_SPONSORSHIP_MARKERS):
            sponsorship_status = "no_sponsorship"
        for marker in (*NO_SPONSORSHIP_MARKERS, DEGREE_MARKER):
            title_cell = title_cell.replace(marker, " ")

        title = _clean_cell(title_cell)
        if not title:
            continue

        link_cell = cells[columns["link"]] if "link" in columns and columns["link"] < len(cells) else ""
        if any(m in link_cell or m in title_cell for m in CLOSED_MARKERS):
            continue  # posting is closed

        url = _pick_apply_url(_extract_urls(link_cell) or _extract_urls(company_cell))
        if not url:
            continue  # nothing to apply to

        location = ""
        if "location" in columns and columns["location"] < len(cells):
            location = _clean_cell(cells[columns["location"]].replace("</br>", "; ").replace("<br>", "; ").replace("<br/>", "; "))

        posted_at = None
        if "posted" in columns and columns["posted"] < len(cells):
            posted_at = _parse_posted(cells[columns["posted"]], now=now)

        jobs.append({
            "company": company,
            "title": title,
            "location": location or None,
            "url": url,
            "posted_at": posted_at,
            "remote": "remote" in location.lower(),
            "sponsorship_status": sponsorship_status,
        })
    return jobs


class GithubReposIngester(Ingester):
    source_name = "github_repos"

    def fetch_readme(self, repo: str) -> str | None:
        """Try the common default branches; the repos differ (Simplify uses dev)."""
        import httpx

        for branch in BRANCHES_TO_TRY:
            try:
                return self.fetch(RAW_URL.format(repo=repo, branch=branch))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                raise
        return None

    def ingest(self, conn: sqlite3.Connection) -> IngestResult:
        result = IngestResult(source=self.source_name)
        seen: set[str] = set()
        for repo in self.config.get("repos", []):
            try:
                markdown = self.fetch_readme(repo)
            except Exception as exc:
                result.errors.append(f"{repo}: {type(exc).__name__}")
                continue
            if markdown is None:
                result.errors.append(f"{repo}: README not found on {', '.join(BRANCHES_TO_TRY)}")
                continue

            for row in parse_readme(markdown):
                ext_id = _external_id(row["url"], row["company"], row["title"], row["location"] or "")
                if ext_id in seen:
                    result.skipped += 1
                    continue
                seen.add(ext_id)
                job = Job(source=self.source_name, external_id=ext_id, **row)
                if db.upsert_job(conn, job):
                    result.new += 1
                else:
                    result.updated += 1
        conn.commit()
        return result
