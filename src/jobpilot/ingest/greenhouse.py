"""Greenhouse public job-board API.

https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true returns
every posting with the full JD as escaped HTML — no scraping, no JS rendering.
This is why postings ingested here arrive with `description` already filled,
unlike the GitHub-repo listings.
"""

from __future__ import annotations

import html as html_lib
import json
import sqlite3

from jobpilot.ingest.base import Ingester, IngestResult
from jobpilot.models import Job
from jobpilot.textutil import html_to_text
from jobpilot import db

API = "https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true"


def parse_jobs(payload: str, company_slug: str) -> list[dict]:
    data = json.loads(payload)
    rows = []
    for item in data.get("jobs", []):
        job_id = item.get("id")
        title = (item.get("title") or "").strip()
        url = item.get("absolute_url")
        if not (job_id and title and url):
            continue
        location = ((item.get("location") or {}).get("name") or "").strip()
        description = html_to_text(html_lib.unescape(item.get("content") or ""))
        company = (item.get("company_name") or company_slug).strip()
        rows.append({
            "company": company,
            "title": title,
            "location": location or None,
            "url": url,
            "description": description or None,
            "posted_at": (item.get("updated_at") or "")[:10] or None,
            "remote": "remote" in location.lower(),
        })
    return rows


class GreenhouseIngester(Ingester):
    source_name = "greenhouse"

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
