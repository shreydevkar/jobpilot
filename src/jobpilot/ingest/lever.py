"""Lever public postings API: https://api.lever.co/v0/postings/{company}?mode=json"""

from __future__ import annotations

import json
import sqlite3

from jobpilot import db
from jobpilot.ingest.base import Ingester, IngestResult
from jobpilot.models import Job
from jobpilot.textutil import html_to_text

API = "https://api.lever.co/v0/postings/{company}?mode=json"


def parse_jobs(payload: str, company_slug: str) -> list[dict]:
    data = json.loads(payload)
    rows = []
    for item in data:
        posting_id = item.get("id")
        title = (item.get("text") or "").strip()
        url = item.get("hostedUrl")
        if not (posting_id and title and url):
            continue
        categories = item.get("categories") or {}
        location = (categories.get("location") or "").strip()

        parts = [item.get("descriptionPlain") or ""]
        for lst in item.get("lists", []):
            parts.append(lst.get("text", ""))
            parts.append(html_to_text(lst.get("content", "")))
        parts.append(item.get("additionalPlain") or "")
        description = "\n".join(p for p in parts if p).strip()

        posted = item.get("createdAt")
        posted_at = None
        if isinstance(posted, (int, float)):
            from datetime import datetime, timezone
            posted_at = datetime.fromtimestamp(posted / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

        rows.append({
            "company": company_slug.replace("-", " ").title(),
            "title": title,
            "location": location or None,
            "url": url,
            "description": description or None,
            "posted_at": posted_at,
            "remote": "remote" in location.lower(),
        })
    return rows


class LeverIngester(Ingester):
    source_name = "lever"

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
