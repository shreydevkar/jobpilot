"""JD text -> the keyword surface an ATS scores against (KEYWORD_TAILORING_SPEC §1).

Runs before bullet selection and rewriting. The extracted profile is the only
thing downstream steps are allowed to optimize *toward* — it never becomes a
source of facts. A keyword reaches the resume only when the base resume already
supports it (see keyword_coverage and quality_check).

Cached by JD hash: the same description never costs a second CLI call.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3

from jobpilot import db
from jobpilot.llm import ClaudeCLI, ClaudeCLIError, render_prompt

# A JD listing 60 "must-haves" is a JD the model misread; it also makes the
# coverage denominator meaningless. Cap each bucket.
MAX_PER_BUCKET = 25
MAX_TERM_CHARS = 80

# ats_phrases carries the same weight as must_have (3.0), so a model that treats it
# as a catch-all silently takes over the denominator: one real JD came back with 2
# must_haves and 19 ats_phrases, which put the achievable ceiling at 6/63 = 9.5% —
# a perfect candidate would still have been refused a resume. The prompt now says
# "credentials only, at most 5"; this cap is what holds when the model ignores it.
MAX_ATS_PHRASES = 5

# An unmatchable term is worse than no term at all. It cannot be matched by any
# honest resume, but it still lands in the coverage DENOMINATOR — so it drags the
# score toward the §6 gate, which then refuses to write a resume that is actually
# fine. Enough of them and the gate becomes unreachable: on one real JD the ceiling
# (every genuine keyword matched) came to 47%, below the 50% gate. The prompt asks
# the model not to emit these; this is the guard for when it does anyway.
MAX_TERM_WORDS = 6

# "8+ years of experience", "5-10 years in analytics". A resume states dates and
# titles; it never contains this string.
_DURATION_RE = re.compile(r"\b\d[\d\s+\-–]*\s*years?\b", re.IGNORECASE)

# An ATS phrase is ONE literal string. "production-quality SQL and Python" is two
# keywords wearing a trench coat, and matches nothing as written.
_CONJUNCTION_RE = re.compile(r"\s(?:and|or)\s", re.IGNORECASE)

# Generic competencies every JD asks for and no resume states literally. They are
# pure denominator: unmatchable by anyone, so they only push the score toward the
# §6 gate. A soft skill earns its place only by naming a concrete practice
# ("technical writing", "incident response") — those are not in this set.
_SOFT_SKILLS = frozenset({
    "communication", "written communication", "verbal communication", "problem solving",
    "attention to detail", "collaboration", "team collaboration", "teamwork",
    "cross functional collaboration", "organizational", "analytical", "interpersonal",
    "leadership", "adaptability", "time management", "critical thinking", "creativity",
    "initiative", "resourcefulness", "continuous improvement", "business impact",
    "strategic alignment", "data driven decision making", "culture", "culture carrier",
    "execution", "ownership", "curiosity", "empathy", "feedback", "holistic thinking",
    "self starter", "detail oriented", "work ethic", "flexibility", "multitasking",
})

# Trailing nouns that turn a competency into a "skill": "analytical skills" -> "analytical".
_SKILL_SUFFIXES = (" skills", " skill", " abilities", " ability", " mindset", " acumen")


def _is_soft_skill(term: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", " ", term.lower()).strip()
    for suffix in _SKILL_SUFFIXES:
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].strip()
            break
    return normalized in _SOFT_SKILLS


def _is_unmatchable(term: str, bucket: str) -> bool:
    if _DURATION_RE.search(term):
        return True
    if len(term.split()) > MAX_TERM_WORDS:
        return True
    if _is_soft_skill(term):
        return True
    return bucket == "ats_phrases" and bool(_CONJUNCTION_RE.search(term))

EMPTY: dict = {
    "must_have": [],
    "important": [],
    "nice_to_have": [],
    "ats_phrases": [],
    "synonyms": {},
}

# Response key -> our column name. Ordered by coverage weight, highest first:
# parse() assigns each term to the first bucket that claims it, so a term the
# model listed twice lands in the bucket that scores it highest.
_BUCKETS = {
    "must_have_keywords": "must_have",      # weight 3
    "ats_phrases": "ats_phrases",           # weight 3
    "important_keywords": "important",      # weight 2
    "nice_to_have_keywords": "nice_to_have",  # weight 1
}


# Bump when extract_keywords.j2 changes in a way that should re-extract stored
# profiles. Without this in the key, a prompt fix silently does nothing: the JD
# hash is unchanged, so every existing job keeps serving its stale profile.
PROMPT_VERSION = "4"


def jd_hash(description: str | None) -> str:
    return hashlib.sha256(f"v{PROMPT_VERSION}:{description or ''}".encode("utf-8")).hexdigest()


def _clean_terms(raw, bucket: str = "must_have") -> list[str]:
    """Dedupe case-insensitively while preserving the JD's original casing —
    the casing is the point (§1: 'Node.js' not 'nodejs'). Drops terms no resume
    could ever match; see _is_unmatchable."""
    out: list[str] = []
    seen: set[str] = set()
    for term in raw or []:
        if not isinstance(term, str):
            continue
        term = term.strip()
        if not term or len(term) > MAX_TERM_CHARS:
            continue
        if _is_unmatchable(term, bucket):
            continue
        if term.lower() in seen:
            continue
        seen.add(term.lower())
        out.append(term)
        if len(out) >= MAX_PER_BUCKET:
            break
    return out


def parse(raw: object) -> dict:
    """Coerce the model's JSON into the stored shape. Never raises."""
    if not isinstance(raw, dict):
        return dict(EMPTY)

    # Buckets are scored at different weights (must_have=3 ... nice_to_have=1), so
    # a term sitting in two of them is counted twice — once at each weight — and
    # inflates the coverage denominator with a keyword that only exists once. Keep
    # each term in its highest-weight bucket only. _BUCKETS is ordered accordingly.
    profile: dict = {}
    claimed: set[str] = set()
    for response_key, column in _BUCKETS.items():
        terms = [t for t in _clean_terms(raw.get(response_key), column) if t.lower() not in claimed]
        if column == "ats_phrases":
            terms = terms[:MAX_ATS_PHRASES]
        claimed.update(t.lower() for t in terms)
        profile[column] = terms

    synonyms: dict[str, list[str]] = {}
    for phrase, equivalents in (raw.get("synonyms") or {}).items():
        if not isinstance(phrase, str) or not isinstance(equivalents, list):
            continue
        terms = _clean_terms(equivalents)
        if phrase.strip() and terms:
            synonyms[phrase.strip()] = terms
    profile["synonyms"] = synonyms
    return profile


def extract(description: str, cli: ClaudeCLI) -> dict:
    prompt = render_prompt("extract_keywords", job_description=description)
    try:
        raw = cli.ask_json(prompt, tier="fast")
    except (json.JSONDecodeError, ClaudeCLIError):
        # A JD we can't parse keywords from is a JD we score 0% coverage against,
        # which the gate would read as "bad fit". An empty profile is honest:
        # it means "no keyword signal", and coverage treats it as unscored.
        return dict(EMPTY)
    return parse(raw)


def load(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM keyword_profiles WHERE job_id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    return {
        "must_have": json.loads(row["must_have"]),
        "important": json.loads(row["important"]),
        "nice_to_have": json.loads(row["nice_to_have"]),
        "ats_phrases": json.loads(row["ats_phrases"]),
        "synonyms": json.loads(row["synonyms"]),
    }


def store(conn: sqlite3.Connection, job_id: int, profile: dict, description: str | None) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO keyword_profiles "
        "(job_id, must_have, important, nice_to_have, ats_phrases, synonyms, jd_hash, extracted_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            job_id,
            json.dumps(profile.get("must_have", [])),
            json.dumps(profile.get("important", [])),
            json.dumps(profile.get("nice_to_have", [])),
            json.dumps(profile.get("ats_phrases", [])),
            json.dumps(profile.get("synonyms", {})),
            jd_hash(description),
            db.utcnow(),
        ),
    )
    conn.commit()


def get_or_extract(conn: sqlite3.Connection, job: dict, cli: ClaudeCLI) -> dict:
    """The entry point the tailor pipeline calls. Re-extracts only when the JD
    text itself has changed since the stored profile was built."""
    description = job.get("description")
    if not description:
        return dict(EMPTY)

    row = conn.execute(
        "SELECT jd_hash FROM keyword_profiles WHERE job_id = ?", (job["id"],)
    ).fetchone()
    if row and row["jd_hash"] == jd_hash(description):
        cached = load(conn, job["id"])
        if cached is not None:
            return cached

    profile = extract(description, cli)
    store(conn, job["id"], profile, description)
    return profile


def is_empty(profile: dict) -> bool:
    """No keyword signal at all — the JD was missing or unparseable. Callers use
    this to skip the coverage gate rather than fail a job for our own blind spot."""
    return not any(profile.get(k) for k in ("must_have", "important", "nice_to_have", "ats_phrases"))
