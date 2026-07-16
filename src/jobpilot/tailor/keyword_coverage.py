"""Measure how much of a JD's keyword surface the tailored resume actually covers
(KEYWORD_TAILORING_SPEC §5).

This module only ever *measures*. It never edits a resume and never adds a term
to one — the coverage number is allowed to be bad. A low score is the signal the
gate acts on (§6), not a target to be met by writing something untrue.
"""

from __future__ import annotations

import re

# §5: must_have=3, important=2, nice_to_have=1, ats_phrase=3.
WEIGHTS = {"must_have": 3.0, "important": 2.0, "nice_to_have": 1.0, "ats_phrases": 3.0}
BUCKETS = ("must_have", "important", "nice_to_have", "ats_phrases")

# A synonym is evidence the resume says the same thing in different words. It's
# real coverage, but an ATS matching literally would miss it — hence half credit.
SYNONYM_CREDIT = 0.5

# §2: bullet selection scores. Deliberately distinct from the coverage weights.
BULLET_POINTS = {"must_have": 3, "important": 2, "nice_to_have": 1}
BULLET_SYNONYM_POINTS = 2

# Gate thresholds (§6).
GOOD_COVERAGE = 0.70
MIN_COVERAGE = 0.50


def _pattern(term: str) -> re.Pattern:
    """Whole-word, case-insensitive. Not \\b: it breaks on terms that end in a
    non-word character — \\bC++\\b can never match, and 'Node.js' would match
    inside 'node.json'. Lookarounds on alphanumerics handle both."""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", re.IGNORECASE)


def _inflections(word: str) -> list[str]:
    """The regular singular/plural counterpart of `word`, or [] if there isn't one.

    Only alphabetic words are inflected: 'C++' and 'Node.js' must be matched
    exactly, and appending an 's' to them would be nonsense. Irregular plurals
    ('analysis' -> 'analyses') are not handled — a wrong variant simply fails to
    match, so the cost of missing one is the status quo, never a false match.
    """
    if not word.isalpha() or len(word) < 3:
        return []
    lower = word.lower()
    if lower.endswith("ies") and len(lower) > 4:
        return [word[:-3] + "y"]
    if lower.endswith("es") and len(lower) > 4 and lower[:-2].endswith(("s", "x", "z", "ch", "sh")):
        return [word[:-2]]
    if lower.endswith("s") and not lower.endswith("ss"):
        return [word[:-1]]
    if lower.endswith("y") and lower[-2] not in "aeiou":
        return [word[:-1] + "ies"]
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return [word + "es"]
    return [word + "s"]


def _variants(term: str) -> list[str]:
    """`term` plus its singular/plural counterpart.

    A JD asking for 'pipelines' is asking for the same thing a resume calls a
    'pipeline'. Scoring that as a miss deflates coverage, and coverage is what
    the §6 gate refuses to write a resume on — so a plural 's' must not be the
    reason a real match is thrown away. Only the final word inflects: in
    'data pipelines' the head noun carries the number.
    """
    words = term.split()
    if not words:
        return [term]
    return [term] + [" ".join(words[:-1] + [alt]) for alt in _inflections(words[-1])]


def contains(text: str, term: str) -> bool:
    """Is `term` present in `text`? Multi-word phrases match as a case-insensitive
    substring (§5); single terms match whole-word. Singular and plural count as
    the same term."""
    term = term.strip()
    if not term:
        return False
    for variant in _variants(term):
        if " " in variant:
            if variant.lower() in text.lower():
                return True
        elif _pattern(variant).search(text):
            return True
    return False


def _synonyms_for(term: str, synonyms: dict) -> list[str]:
    """Equivalent phrasings the JD itself offered for this term."""
    for phrase, equivalents in (synonyms or {}).items():
        if phrase.strip().lower() == term.strip().lower():
            return list(equivalents)
    return []


def matched_by_synonym(text: str, term: str, synonyms: dict) -> bool:
    return any(contains(text, alt) for alt in _synonyms_for(term, synonyms))


def coverage_score(rendered_resume_text: str, profile: dict) -> dict:
    """Weighted keyword presence in the rendered resume, 0.0-1.0.

    A profile with no keywords at all (unfetchable JD) yields score 1.0 with a
    weighted_max of 0: there is nothing to cover, and the gate must not read our
    own missing data as the candidate being a bad fit.
    """
    text = rendered_resume_text or ""
    synonyms = profile.get("synonyms") or {}

    matched: dict[str, list[str]] = {b: [] for b in BUCKETS}
    missed: dict[str, list[str]] = {b: [] for b in BUCKETS}
    via_synonym: list[str] = []
    total = 0.0
    maximum = 0.0

    for bucket in BUCKETS:
        weight = WEIGHTS[bucket]
        for term in profile.get(bucket) or []:
            maximum += weight
            if contains(text, term):
                total += weight
                matched[bucket].append(term)
            elif matched_by_synonym(text, term, synonyms):
                total += weight * SYNONYM_CREDIT
                matched[bucket].append(term)
                via_synonym.append(term)
            else:
                missed[bucket].append(term)

    score = 1.0 if maximum == 0 else total / maximum

    # What the §6 gate actually decides on. `score` spans every bucket, so a resume
    # is dragged below the threshold by nice-to-haves and credentials no single
    # candidate has — one real JD sat at 30% overall while covering 71% of what it
    # REQUIRED. The gate's rationale is "missing most of what the JD requires", and
    # "requires" means must_have. A JD that requires nothing cannot fail the gate.
    required = matched["must_have"] + missed["must_have"]
    must_have_score = 1.0 if not required else len(matched["must_have"]) / len(required)

    return {
        "score": round(score, 4),
        "must_have_score": round(must_have_score, 4),
        "matched": matched,
        "missed": missed,
        "matched_via_synonym": via_synonym,
        "weighted_total": round(total, 2),
        "weighted_max": round(maximum, 2),
    }


def raw_coverage_score(bullet_text: str, profile: dict) -> int:
    """§2 bullet selection: how much of the JD's keyword surface this one bullet
    already covers, truthfully, before any rewrite."""
    synonyms = profile.get("synonyms") or {}
    score = 0
    for bucket, points in BULLET_POINTS.items():
        for term in profile.get(bucket) or []:
            if contains(bullet_text, term):
                score += points

    # +2 when the bullet uses a phrasing the JD listed as equivalent to its own.
    for equivalents in synonyms.values():
        if any(contains(bullet_text, alt) for alt in equivalents):
            score += BULLET_SYNONYM_POINTS
    return score


def missing_must_haves(coverage: dict) -> list[str]:
    return list(coverage["missed"]["must_have"])


def all_missed(coverage: dict) -> list[str]:
    """Every missed term, most important first — what the dashboard shows and
    what the missing-keyword log records."""
    return [term for bucket in BUCKETS for term in coverage["missed"][bucket]]


def band(score: float) -> str:
    """Which band a bare coverage fraction falls in."""
    if score >= GOOD_COVERAGE:
        return "good"
    if score >= MIN_COVERAGE:
        return "low"
    return "poor"


def gate_band(coverage: dict) -> str:
    """The §6 decision: band on must_have coverage, not the all-buckets score.

    This is the function that decides whether a resume gets written. Banding on
    `score` refuses resumes that cover most of what a JD requires but little of
    what it merely prefers — which is every honest resume against a long JD.
    """
    return band(coverage.get("must_have_score", coverage.get("score", 0.0)))
