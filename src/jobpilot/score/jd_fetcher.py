"""Fetch full job-description text for ingested jobs (Phase 2 prerequisite).

The GitHub-repo listings only carry title/company/location/URL; scoring needs
the JD body. Greenhouse, Lever and Ashby expose public JSON APIs whose payload
is the JD itself — always trustworthy. Everything else falls back to scraping
page HTML, which frequently returns a careers-page *listing* (a wall of other
roles' titles) rather than this job's description. `looks_like_jd` rejects
those: a wrong description is worse than none, because it poisons requirement
extraction, fit scoring, and later resume tailoring.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from urllib.parse import urlparse

from jobpilot.net import PoliteClient
from jobpilot.textutil import MAX_DESCRIPTION_CHARS, html_to_text

MIN_USEFUL_CHARS = 400  # shorter than this is a JS shell, not a JD

__all__ = ["JDFetcher", "looks_like_jd", "MAX_DESCRIPTION_CHARS", "MIN_USEFUL_CHARS"]

_GREENHOUSE = re.compile(r"greenhouse\.io/(?:embed/job_app\?.*token=|([^/]+)/jobs/)(\d+)")
_GREENHOUSE_BOARD = re.compile(r"job-boards(?:\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)")
_LEVER = re.compile(r"jobs\.(?:eu\.)?lever\.co/([^/]+)/([0-9a-f-]{36})")

# Phrases that appear in prose job descriptions but not in navigation menus.
_JD_MARKERS = (
    "responsibilities", "qualifications", "requirements", "what you'll do",
    "what you will do", "about the role", "about this role", "we are looking for",
    "we're looking for", "you will", "you'll", "minimum qualifications",
    "preferred qualifications", "basic qualifications", "your impact",
    "what we offer", "benefits", "equal opportunity", "compensation",
    "who you are", "the role", "job description",
)


def looks_like_jd(text: str) -> bool:
    """True if scraped text reads like one job's description.

    A careers *listing* page is mostly short link labels — many lines, few
    words each, and none of the prose markers a real JD always carries.
    """
    if not text or len(text) < MIN_USEFUL_CHARS:
        return False

    lowered = text.lower()
    markers = sum(1 for m in _JD_MARKERS if m in lowered)
    if markers == 0:
        return False

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines:
        avg_words = sum(len(ln.split()) for ln in lines) / len(lines)
        # Listing pages average ~1-3 words/line (job titles, city names).
        # Real JDs run to sentences. Require either prose-ish lines or several
        # independent markers.
        if avg_words < 4 and markers < 3:
            return False
    return True


class JDFetcher:
    def __init__(self, http: PoliteClient | None = None):
        self._http = http or PoliteClient()

    def fetch(self, url: str) -> str | None:
        """Return JD text, or None if the page yields nothing trustworthy."""
        text = self._fetch_structured(url)
        if text is not None:
            # Structured API payloads ARE the description; only length-check them.
            text = text.strip()
            return text if len(text) >= MIN_USEFUL_CHARS else None

        try:
            scraped = html_to_text(self._http.get_text(url)).strip()
        except Exception:
            return None
        return scraped if looks_like_jd(scraped) else None

    def _fetch_structured(self, url: str) -> str | None:
        """Try the Greenhouse/Lever public JSON APIs before scraping HTML."""
        m = _GREENHOUSE_BOARD.search(url) or _GREENHOUSE.search(url)
        if m and m.group(1):
            board, job_id = m.group(1), m.group(2)
            api = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
            try:
                data = json.loads(self._http.get_text(api))
                return html_to_text(html_lib.unescape(data.get("content", "")))
            except Exception:
                return None
        m = _LEVER.search(url)
        if m:
            company, posting = m.group(1), m.group(2)
            api = f"https://api.lever.co/v0/postings/{company}/{posting}"
            try:
                data = json.loads(self._http.get_text(api))
                parts = [data.get("descriptionPlain", "")]
                for lst in data.get("lists", []):
                    parts.append(lst.get("text", ""))
                    parts.append(html_to_text(lst.get("content", "")))
                parts.append(data.get("additionalPlain", ""))
                return "\n".join(p for p in parts if p)
            except Exception:
                return None
        return None

    def close(self) -> None:
        self._http.close()
