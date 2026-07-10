"""Rewrite resume bullets to emphasize JD-relevant angles (PLAN.md §10, §11).

Two safety properties, both enforced here rather than trusted to the prompt:
  1. A rewrite that fails quality_check is discarded — we keep the original.
  2. Bullets are only ever reordered/reworded. Nothing is added or removed from
     the candidate's factual record.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from jobpilot.llm import ClaudeCLI, render_prompt
from jobpilot.tailor import quality_check

MAX_JD_SUMMARY_CHARS = 2_500

_FENCE_RE = re.compile(r"^```[a-z]*\s*|\s*```$", re.MULTILINE)
_LEAD_BULLET_RE = re.compile(r"^\s*[-•*]\s+")
# Chatty openers the model sometimes prepends despite instructions.
_PREAMBLE_RE = re.compile(
    r"^(here'?s?|here is|sure|certainly|rewritten|revised|tailored|output)\b.*?[:\-]\s*",
    re.IGNORECASE,
)


def extract_bullet(raw: str, original: str) -> str:
    """Pull a single bullet line out of whatever the CLI returned.

    Headless Claude occasionally answers with a preamble, a fenced block, or a
    short essay. Rather than reject all of that as 'fabrication' (which is
    technically true but useless), recover the intended line: among candidate
    lines, take the one closest in length to the original.
    """
    text = _FENCE_RE.sub("", raw.strip()).strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""

    candidates = []
    for line in lines:
        line = _LEAD_BULLET_RE.sub("", line)
        line = _PREAMBLE_RE.sub("", line).strip()
        line = line.strip('"').strip("'").strip()
        if len(line.split()) >= 4:  # ignore stray fragments and headers
            candidates.append(line)
    if not candidates:
        return lines[-1].strip()

    target = len(original.split())
    return min(candidates, key=lambda c: abs(len(c.split()) - target))


@dataclass
class BulletResult:
    bullet_id: str
    original: str
    final: str
    rewritten: bool
    reasons: list[str]


def jd_summary(job: dict, requirements: dict | None = None) -> str:
    """The slice of the JD the rewriter needs: title plus must-have requirements,
    falling back to the head of the description."""
    parts = [f"{job['title']} at {job['company']}"]
    musts = (requirements or {}).get("must_have") or []
    if musts:
        parts.append("Key requirements:")
        parts.extend(f"- {m['text']}" for m in musts[:10])
    elif job.get("description"):
        parts.append(job["description"][:MAX_JD_SUMMARY_CHARS])
    return "\n".join(parts)[:MAX_JD_SUMMARY_CHARS]


def relevance(bullet: dict, requirements: dict | None) -> int:
    """How many JD requirement texts mention one of this bullet's tags."""
    reqs = (requirements or {}).get("must_have", []) + (requirements or {}).get("nice_to_have", [])
    if not reqs:
        return 0
    blob = " ".join(r["text"].lower() for r in reqs)
    return sum(1 for tag in bullet.get("tags", []) if tag.lower() in blob)


def rewrite_bullet(bullet: dict, summary: str, cli: ClaudeCLI, job_id: int | None = None) -> BulletResult:
    original = bullet["text"]
    prompt = render_prompt("tailor_bullet", jd_summary=summary, original_bullet=original)
    candidate = extract_bullet(cli.ask(prompt, tier="default"), original)

    result = quality_check.check_bullet(original, candidate)
    if not result.ok:
        quality_check.log_rejection(job_id, bullet.get("id", "?"), original, candidate, result.reasons)
        return BulletResult(bullet.get("id", "?"), original, original, False, result.reasons)
    return BulletResult(bullet.get("id", "?"), original, candidate, True, [])


def tailor_section(
    entries: list[dict],
    summary: str,
    requirements: dict | None,
    cli: ClaudeCLI,
    job_id: int | None = None,
) -> tuple[list[dict], list[BulletResult]]:
    """Rewrite each entry's bullets and sort bullets by JD relevance.

    Entry order (jobs, projects) is never changed — chronology is a fact.
    Only bullets *within* an entry are reordered, most JD-relevant first (§14.3
    'relevance ordering' is what the strength score rewards).
    """
    out_entries: list[dict] = []
    results: list[BulletResult] = []

    for entry in entries:
        tailored_bullets = []
        for bullet in entry.get("bullets", []):
            res = rewrite_bullet(bullet, summary, cli, job_id)
            results.append(res)
            tailored_bullets.append({**bullet, "text": res.final,
                                     "_relevance": relevance(bullet, requirements)})

        tailored_bullets.sort(key=lambda b: b["_relevance"], reverse=True)
        for b in tailored_bullets:
            b.pop("_relevance", None)
        out_entries.append({**entry, "bullets": tailored_bullets})

    return out_entries, results


def tailor_resume(resume: dict, job: dict, requirements: dict | None, cli: ClaudeCLI) -> tuple[dict, list[BulletResult]]:
    from jobpilot.tailor.resume_builder import BULLET_SECTIONS

    summary = jd_summary(job, requirements)
    tailored = dict(resume)
    all_results: list[BulletResult] = []

    for section in BULLET_SECTIONS:
        if resume.get(section):
            entries, results = tailor_section(resume[section], summary, requirements, cli, job.get("id"))
            tailored[section] = entries
            all_results.extend(results)

    return tailored, all_results
