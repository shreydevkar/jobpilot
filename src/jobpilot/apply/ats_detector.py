"""Identify which ATS an application URL belongs to (PLAN.md §12)."""

from __future__ import annotations

import re
from urllib.parse import urlparse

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
    host = (urlparse(url).netloc or "").lower().split(":")[0]
    for name, pattern in _HOST_PATTERNS:
        if pattern.search(host):
            return name
    return UNKNOWN


def is_supported(url: str) -> bool:
    return detect(url) in SUPPORTED
