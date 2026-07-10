"""Polite HTTP shared by all outbound fetching (PLAN.md §2).

Every request: honest User-Agent, max 1 request per 3 seconds per domain,
robots.txt respected via urllib.robotparser.
"""

from __future__ import annotations

import os
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

# §2: identify honestly as a personal tool, never impersonate a browser.
# Set JOBPILOT_CONTACT to your email or profile URL so site owners can reach you.
_CONTACT = os.environ.get("JOBPILOT_CONTACT", "https://github.com/shreydevkar/jobpilot")
USER_AGENT = f"JobPilot/0.1 (personal job-search tool; +{_CONTACT})"
MIN_SECONDS_PER_DOMAIN = 3.0


class PoliteClient:
    def __init__(self, timeout: float = 30.0):
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
            transport=httpx.HTTPTransport(retries=2),
        )

    def get(self, url: str) -> httpx.Response:
        """GET with rate limiting and robots.txt check. Raises on HTTP errors."""
        if not self._robots_allows(url):
            raise PermissionError(f"robots.txt disallows fetching {url}")
        self._throttle(urlparse(url).netloc)
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp

    def get_text(self, url: str) -> str:
        return self.get(url).text

    def _throttle(self, domain: str) -> None:
        last = self._last_request.get(domain)
        if last is not None:
            wait = MIN_SECONDS_PER_DOMAIN - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request[domain] = time.monotonic()

    def _robots_allows(self, url: str) -> bool:
        domain = urlparse(url).netloc
        rp = self._robots.get(domain)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                self._throttle(domain)
                resp = self._client.get(f"https://{domain}/robots.txt")
                if resp.status_code >= 400:
                    rp.parse([])  # no robots.txt -> everything allowed
                else:
                    rp.parse(resp.text.splitlines())
            except httpx.HTTPError:
                rp.parse([])
            self._robots[domain] = rp
        return rp.can_fetch(USER_AGENT, url)

    def close(self) -> None:
        self._client.close()
