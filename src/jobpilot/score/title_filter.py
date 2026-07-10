"""Cheap, deterministic pre-filter run before any claude CLI call.

Company job boards carry every role they have open — senior, management, sales,
recruiting. Sending those to the LLM wastes the user's subscription quota
(§10.1) to learn what a regex already knows. Anything excluded here is scored 0
with a reason and never reaches the LLM.
"""

from __future__ import annotations

import re

# Phrases that LOOK senior but are real individual-contributor titles.
# "Member of Technical Staff" is the canonical trap: it contains "staff".
ALLOWLIST_PHRASES = (
    "member of technical staff",
    "technical staff engineer",  # some boards use this for IC roles
)

# Word-boundary patterns. "\blead\b" won't fire on "Leadership Program";
# "\bsr\b" won't fire on "SRE".
SENIORITY_PATTERNS = (
    r"\bsenior\b", r"\bsr\.?\b", r"\bstaff\b", r"\bprincipal\b", r"\blead\b",
    r"\bmanager\b", r"\bdirector\b", r"\bhead of\b", r"\bvp\b", r"\bvice president\b",
    r"\bdistinguished\b", r"\bfellow\b", r"\barchitect\b", r"\bexecutive\b",
    r"\bchief\b", r"\bii+\b", r"\biv\b",  # roman numerals: II, III, IV
)

# Roles outside the user's three tracks entirely (swe / ds / finance).
OFF_TRACK_PATTERNS = (
    r"\brecruiter\b", r"\brecruiting\b", r"\bsales\b", r"\baccount executive\b",
    r"\bmarketing\b", r"\bdesigner\b", r"\bproduct design\b", r"\bux\b",
    r"\bproduct manager\b", r"\bprogram manager\b", r"\bproject manager\b",
    r"\bcustomer success\b", r"\bsupport engineer\b",
    r"\bsolutions? (?:architect|consultant)\b",
    r"\bcounsel\b", r"\blegal\b", r"\bparalegal\b", r"\baccountant\b",
    r"\bhr\b", r"\bpeople operations\b", r"\boffice manager\b",
    r"\bteacher\b", r"\bnurse\b", r"\bphysician\b",
    r"\bintern\b", r"\binternship\b",  # user wants new-grad full-time
    r"\bphd\b", r"\bph\.d\b",  # PhD-required research roles
)

_SENIORITY_RE = re.compile("|".join(SENIORITY_PATTERNS), re.IGNORECASE)
_OFF_TRACK_RE = re.compile("|".join(OFF_TRACK_PATTERNS), re.IGNORECASE)


def _allowlisted(lowered: str) -> bool:
    return any(phrase in lowered for phrase in ALLOWLIST_PHRASES)


def exclusion_reason(title: str, profile_exclusions: list[str] | None = None) -> str | None:
    """Return a human-readable reason to skip this job, or None to keep it."""
    lowered = title.lower()

    if _allowlisted(lowered):
        return None

    match = _SENIORITY_RE.search(lowered)
    if match:
        return f"senior-level title (matched '{match.group(0).strip()}')"

    match = _OFF_TRACK_RE.search(lowered)
    if match:
        return f"outside target tracks (matched '{match.group(0).strip()}')"

    # profile.yaml `exclusions:` — user-editable, applied as case-insensitive
    # substrings so entries like "Lead " keep working as written.
    for term in profile_exclusions or []:
        if term.strip().lower() in lowered:
            return f"profile exclusion ('{term.strip()}')"
    return None


def is_excluded(title: str, profile_exclusions: list[str] | None = None) -> bool:
    return exclusion_reason(title, profile_exclusions) is not None
