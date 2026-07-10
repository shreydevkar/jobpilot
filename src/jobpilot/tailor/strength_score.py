"""Application Strength Score (PLAN.md §11.5).

Distinct from fit_score. Fit asks "does this job suit me?"; strength asks
"would this application survive their screen?" — modeled on how ATS keyword
filters and AI recruiters actually rank.

Deterministic, free, instant. The optional AI-screener simulation lives in
`simulate_screen()` and costs one claude CLI call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jobpilot.llm import ClaudeCLI, render_prompt

WEIGHTS = {
    "keyword_coverage": 0.40,
    "knockouts": 0.20,
    "title_alignment": 0.15,
    "quantification": 0.10,
    "parseability": 0.10,
    "relevance_ordering": 0.05,
}

# A failed knockout caps the total. Real screens hard-reject; they don't deduct.
KNOCKOUT_CAP = 40.0

# Common ATS synonym collisions. Keys and values are matched case-insensitively.
SYNONYMS = {
    "golang": "go", "js": "javascript", "ts": "typescript", "py": "python",
    "k8s": "kubernetes", "postgres": "postgresql", "ml": "machine learning",
    "nlp": "natural language processing", "ai": "artificial intelligence",
    "sklearn": "scikit-learn", "gcp": "google cloud", "oop": "object-oriented",
    "ci/cd": "continuous integration", "rdbms": "sql",
}

_NUMBER_RE = re.compile(r"\b\d[\d,.]*\s*%|\b\d[\d,.]*x\b|\$\s?\d|\b\d{2,}\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-/]*", re.IGNORECASE)

_AUTH_KNOCKOUT_RE = re.compile(
    r"(without (?:the need for )?sponsorship|no sponsorship|not sponsor|"
    r"us citizen|u\.s\. citizen|security clearance|citizens only)", re.IGNORECASE
)
_DEGREE_KNOCKOUT_RE = re.compile(r"\b(phd|ph\.d|doctorate|master'?s (?:degree )?required)\b", re.IGNORECASE)
_YEARS_RE = re.compile(r"\b(\d+)\+?\s*years?\b", re.IGNORECASE)


@dataclass
class StrengthResult:
    score: float
    capped_by_knockout: bool
    components: dict[str, float]
    missing_keywords: list[str] = field(default_factory=list)
    matched_keywords: list[str] = field(default_factory=list)
    knockout_failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def gaps(self) -> list[str]:
        out = list(self.knockout_failures)
        if self.missing_keywords:
            out.append("missing keywords: " + ", ".join(self.missing_keywords[:8]))
        out.extend(self.notes)
        return out


def _normalize(term: str) -> str:
    t = term.lower().strip()
    return SYNONYMS.get(t, t)


def _resume_terms(resume_text: str) -> set[str]:
    terms = {_normalize(w) for w in _WORD_RE.findall(resume_text)}
    # Also index two-word phrases so "machine learning" can match.
    words = [w.lower() for w in _WORD_RE.findall(resume_text)]
    terms |= {f"{a} {b}" for a, b in zip(words, words[1:])}
    return terms


def _requirement_present(req_text: str, resume_terms: set[str]) -> bool:
    """Is this requirement covered by the resume?

    When the requirement names concrete technologies ("Proficiency in Python and
    Go"), those are what an ATS keyword-matches on — every named technology must
    appear. Otherwise fall back to a majority overlap of its meaningful words,
    which keeps a single incidental word ("experience") from scoring a match.
    """
    from jobpilot.tailor.quality_check import _TECH_TOKENS

    tokens = [_normalize(t) for t in _WORD_RE.findall(req_text) if len(t) > 1]
    interesting = [t for t in tokens if t not in _STOPWORDS]
    if not interesting:
        return False

    tech = [t for t in interesting if t in _TECH_TOKENS or _normalize(t) in _TECH_TOKENS]
    if tech:
        # "Python or Go" is satisfied by either; "Python and SQL" needs both.
        alternation = bool(re.search(r"\bor\b|/", req_text, re.IGNORECASE))
        matcher = any if alternation else all
        return matcher(t in resume_terms for t in tech)

    hits = sum(1 for t in interesting if t in resume_terms)
    return hits / len(interesting) >= 0.6


_STOPWORDS = {
    "and", "the", "with", "for", "you", "our", "are", "have", "has", "will", "years",
    "experience", "strong", "ability", "work", "working", "knowledge", "skills",
    "understanding", "familiarity", "proficiency", "related", "field", "degree",
    "plus", "bonus", "such", "including", "similar", "etc", "using", "use",
}


# Categories that carry ATS keywords. 'experience' matters as much as 'skill':
# "2+ years in Java, Scala, or C++" is where the technology names actually live.
# 'education' and 'auth' are knockouts, handled separately.
KEYWORD_CATEGORIES = {"skill", "experience"}


def keyword_coverage(requirements: dict, resume_text: str) -> tuple[float, list[str], list[str]]:
    """Must-haves at full weight, nice-to-haves at half (§11.5)."""
    terms = _resume_terms(resume_text)
    weighted: list[tuple[str, float]] = []
    weighted += [(r["text"], 1.0) for r in requirements.get("must_have", [])
                 if r.get("category") in KEYWORD_CATEGORIES]
    weighted += [(r["text"], 0.5) for r in requirements.get("nice_to_have", [])
                 if r.get("category") in KEYWORD_CATEGORIES]

    if not weighted:
        return 0.5, [], []  # no keyword signal: neutral, neither reward nor punish

    got, missing, earned = [], [], 0.0
    for text, weight in weighted:
        if _requirement_present(text, terms):
            earned += weight
            got.append(text)
        else:
            missing.append(text)
    return earned / sum(w for _, w in weighted), got, missing


def knockouts(job: dict, requirements: dict, profile: dict, resume_text: str) -> tuple[float, list[str]]:
    """Work authorization, degree, years of experience. Any failure caps the score."""
    failures: list[str] = []
    blob = " ".join(
        [job.get("description") or ""]
        + [r["text"] for r in requirements.get("must_have", [])]
        + [r["text"] for r in requirements.get("disqualifiers", [])]
    )

    requires_sponsorship = (profile.get("visa") or {}).get("requires_sponsorship", False)
    if requires_sponsorship:
        if job.get("sponsorship_status") == "no_sponsorship" or _AUTH_KNOCKOUT_RE.search(blob):
            failures.append("work authorization: posting requires status you don't have (F-1 needs sponsorship)")

    if _DEGREE_KNOCKOUT_RE.search(blob):
        failures.append("degree: posting requires an advanced degree")

    years_required = requirements.get("years_experience_required")
    if years_required is None:
        matches = [int(m) for m in _YEARS_RE.findall(blob)]
        years_required = max(matches) if matches else None
    if years_required and years_required > 2:
        failures.append(f"experience: posting asks for {years_required}+ years")

    return (0.0 if failures else 1.0), failures


def title_alignment(job_title: str, profile: dict) -> float:
    targets: list[str] = []
    for titles in (profile.get("target_titles") or {}).values():
        targets.extend(t.lower() for t in titles)
    if not targets:
        return 0.5
    jt = job_title.lower()
    if any(t == jt for t in targets):
        return 1.0
    job_words = set(_WORD_RE.findall(jt))
    best = 0.0
    for target in targets:
        target_words = set(_WORD_RE.findall(target))
        if not target_words:
            continue
        overlap = len(job_words & target_words) / len(target_words)
        best = max(best, overlap)
    return min(1.0, best)


def _all_bullets(resume: dict) -> list[dict]:
    from jobpilot.tailor.resume_builder import BULLET_SECTIONS

    return [b for section in BULLET_SECTIONS
            for entry in resume.get(section, []) for b in entry.get("bullets", [])]


def quantification(resume: dict) -> float:
    bullets = [b["text"] for b in _all_bullets(resume)]
    if not bullets:
        return 0.0
    with_numbers = sum(1 for b in bullets if _NUMBER_RE.search(b))
    # ~half of bullets carrying a metric is a strong resume; scale to that.
    return min(1.0, (with_numbers / len(bullets)) / 0.5)


def parseability(resume: dict) -> tuple[float, list[str]]:
    """We build the docx ourselves (single column, no tables/images), so this is
    about the content, not the layout: standard sections present, contact line
    parseable, bullets not absurdly long."""
    notes: list[str] = []
    score = 1.0

    if not resume.get("education"):
        notes.append("parseability: no EDUCATION section")
        score -= 0.3
    if not resume.get("experience") and not resume.get("projects"):
        notes.append("parseability: no EXPERIENCE or PROJECTS section")
        score -= 0.3
    contact = (resume.get("header") or {}).get("contact_line", "")
    if "@" not in contact:
        notes.append("parseability: no email in contact line")
        score -= 0.2

    long_bullets = [b["text"] for b in _all_bullets(resume) if len(b["text"].split()) > 45]
    if long_bullets:
        notes.append(f"parseability: {len(long_bullets)} bullet(s) longer than 45 words")
        score -= 0.2

    return max(0.0, score), notes


def relevance_ordering(resume: dict, requirements: dict) -> float:
    """Do JD-relevant bullets appear in the top half of each entry?"""
    from jobpilot.tailor.bullet_rewriter import relevance
    from jobpilot.tailor.resume_builder import BULLET_SECTIONS

    scored, total = 0.0, 0
    for section in BULLET_SECTIONS:
        for entry in resume.get(section, []):
            bullets = entry.get("bullets", [])
            if len(bullets) < 2:
                continue
            half = max(1, len(bullets) // 2)
            relevances = [relevance(b, requirements) for b in bullets]
            if not any(relevances):
                continue
            top_half = sum(relevances[:half])
            scored += top_half / sum(relevances)
            total += 1
    return scored / total if total else 0.5


def compute(resume: dict, job: dict, requirements: dict, profile: dict) -> StrengthResult:
    resume_text = _resume_as_text(resume)

    coverage, matched, missing = keyword_coverage(requirements, resume_text)
    knock, knock_failures = knockouts(job, requirements, profile, resume_text)
    parse, parse_notes = parseability(resume)

    components = {
        "keyword_coverage": coverage,
        "knockouts": knock,
        "title_alignment": title_alignment(job.get("title", ""), profile),
        "quantification": quantification(resume),
        "parseability": parse,
        "relevance_ordering": relevance_ordering(resume, requirements),
    }
    raw = 100 * sum(WEIGHTS[name] * value for name, value in components.items())

    capped = bool(knock_failures)
    score = min(raw, KNOCKOUT_CAP) if capped else raw

    return StrengthResult(
        score=round(score, 1),
        capped_by_knockout=capped,
        components=components,
        matched_keywords=matched,
        missing_keywords=missing,
        knockout_failures=knock_failures,
        notes=parse_notes,
    )


def _resume_as_text(resume: dict) -> str:
    from jobpilot.tailor.resume_builder import to_text

    return to_text(resume)


def simulate_screen(resume: dict, job: dict, cli: ClaudeCLI) -> dict:
    """Optional one-call AI-recruiter simulation (§11.5). Opt-in, cached."""
    prompt = render_prompt(
        "screen_resume",
        job={"title": job["title"], "company": job["company"],
             "description": (job.get("description") or "")[:8000]},
        resume_text=_resume_as_text(resume)[:8000],
    )
    raw = cli.ask_json(prompt, tier="default")
    if not isinstance(raw, dict):
        return {"score": None, "verdict": "unknown", "gaps": [], "strengths": []}

    score = raw.get("score")
    verdict = raw.get("verdict")
    return {
        "score": int(score) if isinstance(score, (int, float)) and 0 <= score <= 100 else None,
        "verdict": verdict if verdict in ("advance", "maybe", "reject") else "unknown",
        "gaps": [str(g)[:200] for g in (raw.get("gaps") or [])][:3],
        "strengths": [str(s)[:200] for s in (raw.get("strengths") or [])][:2],
    }
