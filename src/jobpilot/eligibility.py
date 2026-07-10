"""Hard eligibility checks, shared by fit scoring and application strength.

A knockout is a requirement that makes an application futile no matter how well
it matches otherwise: a PhD you don't have, five years you haven't worked, a
citizenship you don't hold. Real screens reject on these rather than discount,
so both scorers cap rather than deduct.

This lives outside score/ and tailor/ so the two can't drift apart: a job the
fit ranking calls a 96 must not turn out to be a knockout at tailoring time.
"""

from __future__ import annotations

import re

# Any failed knockout caps the score here.
KNOCKOUT_CAP = 40.0

# Years of experience above this are treated as out of reach for a new grad.
MAX_NEW_GRAD_YEARS = 2

_AUTH_RE = re.compile(
    r"(without (?:the need for )?sponsorship|no sponsorship|not sponsor|"
    r"us citizen|u\.s\. citizen|security clearance|citizens only)",
    re.IGNORECASE,
)
# "PhD or equivalent experience" is an invitation, not a wall — don't knock out.
_DEGREE_RE = re.compile(
    r"\b(ph\.?d\.?|doctorate)\b(?!.{0,40}\b(or equivalent|or relevant experience|preferred|nice to have|a plus)\b)"
    r"|\bmaster'?s (?:degree )?required\b",
    re.IGNORECASE,
)
_YEARS_RE = re.compile(r"\b(\d+)\+?\s*years?\b", re.IGNORECASE)


def _requirement_texts(requirements: dict) -> list[str]:
    out = []
    for kind in ("must_have", "disqualifiers"):
        for item in requirements.get(kind) or []:
            text = item.get("text") if isinstance(item, dict) else str(item)
            if text:
                out.append(text)
    return out


def check(job: dict, requirements: dict, profile: dict) -> list[str]:
    """Return human-readable knockout failures. Empty means eligible."""
    failures: list[str] = []
    must_have_blob = " ".join(_requirement_texts(requirements))

    # Work authorization. The JD body is only consulted for the auth check —
    # a description mentioning "PhD" in passing shouldn't disqualify the job.
    if (profile.get("visa") or {}).get("requires_sponsorship"):
        auth_blob = f"{must_have_blob} {job.get('description') or ''}"
        if job.get("sponsorship_status") == "no_sponsorship" or _AUTH_RE.search(auth_blob):
            failures.append("work authorization: posting requires status you don't have")

    if _DEGREE_RE.search(must_have_blob):
        failures.append("degree: an advanced degree is a stated requirement")

    years = requirements.get("years_experience_required")
    if years is None:
        matches = [int(m) for m in _YEARS_RE.findall(must_have_blob)]
        years = max(matches) if matches else None
    if years and years > MAX_NEW_GRAD_YEARS:
        failures.append(f"experience: posting asks for {years}+ years")

    return failures


def cap(score: float, failures: list[str]) -> float:
    return min(score, KNOCKOUT_CAP) if failures else score
