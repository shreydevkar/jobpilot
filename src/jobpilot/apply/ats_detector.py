"""Identify which ATS an application URL belongs to (PLAN.md §12)."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

GREENHOUSE = "greenhouse"
LEVER = "lever"
ASHBY = "ashby"
WORKDAY = "workday"
UNKNOWN = "unknown"

_HOST_PATTERNS = (
    (GREENHOUSE, re.compile(r"(^|\.)(greenhouse\.io|job-boards(\.eu)?\.greenhouse\.io)$")),
    (LEVER, re.compile(r"(^|\.)lever\.co$")),
    (ASHBY, re.compile(r"(^|\.)ashbyhq\.com$")),
    (WORKDAY, re.compile(r"(^|\.)myworkdayjobs\.com$|(^|\.)workday\.com$")),
)

SUPPORTED = (GREENHOUSE, LEVER, ASHBY)


def detect(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.netloc or "").lower().split(":")[0]
    for name, pattern in _HOST_PATTERNS:
        if pattern.search(host):
            return name
    # Greenhouse boards embedded on a company's own careers site keep the job
    # id in a gh_jid query param (akunacapital.com/careers/job/...?gh_jid=123,
    # brex.com/careers/...?gh_jid=456). The host says nothing; the param does.
    if "gh_jid" in parse_qs(parsed.query):
        return GREENHOUSE
    return UNKNOWN


def is_supported(url: str) -> bool:
    return detect(url) in SUPPORTED
