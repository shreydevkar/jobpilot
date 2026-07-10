"""Ashby public job-board API.

https://api.ashbyhq.com/posting-api/job-board/{company}?includeCompensation=true
returns a JSON list of postings with plain-text and HTML descriptions.
"""

from __future__ import annotations

import json
import sqlite3

from jobpilot import db
from jobpilot.ingest.base import Ingester, IngestResult
from jobpilot.models import Job
from jobpilot.textutil import html_to_text

API = "https://api.ashbyhq.com/posting-api/job-board/{company}"


def parse_jobs(payload: str, company_slug: str) -> list[dict]:
    data = json.loads(payload)
    rows = []
    for item in data.get("jobs", []):
        posting_id = item.get("id")
        title = (item.get("title") or "").strip()
        url = item.get("jobUrl") or item.get("applyUrl")
        if not (posting_id and title and url):
            continue
        location = (item.get("location") or "").strip()
        description = (item.get("descriptionPlain") or "").strip()
        if not description:
            description = html_to_text(item.get("descriptionHtml") or "")
        rows.append({
            "company": (item.get("companyName") or company_slug).strip(),
            "title": title,
            "location": location or None,
            "url": url,
            "description": description or None,
            "posted_at": (item.get("publishedAt") or "")[:10] or None,
            "remote": bool(item.get("isRemote")) or "remote" in location.lower(),
        })
    return rows


class AshbyIngester(Ingester):
    source_name = "ashby"

    def ingest(self, conn: sqlite3.Connection) -> IngestResult:
        result = IngestResult(source=self.source_name)
        for company in self.config.get("companies", []):
            try:
                payload = self.fetch(API.format(company=company))
                rows = parse_jobs(payload, company)
            except Exception as exc:
                result.errors.append(f"{company}: {type(exc).__name__}")
                continue
            for row in rows:
                job = Job(source=self.source_name, external_id=f"{company}:{row['url'].rstrip('/').split('/')[-1]}", **row)
                if db.upsert_job(conn, job):
                    result.new += 1
                else:
                    result.updated += 1
        conn.commit()
        return result
