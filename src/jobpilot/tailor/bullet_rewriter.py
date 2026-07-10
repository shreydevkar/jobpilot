"""Rewrite resume bullets to emphasize JD-relevant angles (PLAN.md §10, §11).

Two safety properties, both enforced here rather than trusted to the prompt:
  1. A rewrite that fails quality_check is discarded — we keep the original.
  2. Bullets are only ever reordered/reworded. Nothing is added or removed from
     the candidate's factual record.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from jobpilot.llm import ClaudeCLI, ClaudeCLIError, render_prompt
from jobpilot.tailor import quality_check

MAX_JD_SUMMARY_CHARS = 2_500

# One call per bullet costs ~25 calls per tailor against a 200/hour ceiling
# (§10.1), which caps the whole tool at ~8 jobs/hour. Bullets in a resume all
# share one JD summary, so they batch cleanly. Chunked because a 40-bullet
# prompt invites truncated JSON.
BULLET_BATCH_SIZE = 12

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


def _chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


def batch_candidates(bullets: list[dict], summary: str, cli: ClaudeCLI) -> dict[str, str]:
    """Rewrite many bullets per CLI call. Returns {bullet_id: candidate text}.

    Every returned candidate still passes through quality_check individually —
    batching changes the call count, never the safety properties. An id missing
    from the result simply falls back to its own single-bullet call.

    QuotaExhausted deliberately propagates: §10.1 says abort the batch, don't
    quietly degrade to 24 more calls.
    """
    out: dict[str, str] = {}
    payload = [{"id": b["id"], "text": b["text"]} for b in bullets if b.get("id")]

    for chunk in _chunks(payload, BULLET_BATCH_SIZE):
        prompt = render_prompt("tailor_bullets_batch", jd_summary=summary, bullets=chunk)
        try:
            data = cli.ask_json(prompt, tier="default")
        except (json.JSONDecodeError, ClaudeCLIError):
            continue  # this chunk falls back to per-bullet calls
        if not isinstance(data, list):
            continue
        wanted = {b["id"] for b in chunk}
        for item in data:
            if not isinstance(item, dict):
                continue
            bid, text = item.get("id"), item.get("text")
            # Ignore ids we never asked for: a model that invents one has
            # probably also blended bullets together.
            if isinstance(bid, str) and isinstance(text, str) and bid in wanted:
                out[bid] = text
    return out


def rewrite_bullet(
    bullet: dict,
    summary: str,
    cli: ClaudeCLI,
    job_id: int | None = None,
    candidate: str | None = None,
) -> BulletResult:
    """Gate one bullet. `candidate` short-circuits the CLI call when a batch
    already produced a rewrite for this bullet."""
    original = bullet["text"]
    if candidate is None:
        prompt = render_prompt("tailor_bullet", jd_summary=summary, original_bullet=original)
        candidate = cli.ask(prompt, tier="default")
    candidate = extract_bullet(candidate, original)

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
    candidates: dict[str, str] | None = None,
) -> tuple[list[dict], list[BulletResult]]:
    """Rewrite each entry's bullets and sort bullets by JD relevance.

    Entry order (jobs, projects) is never changed — chronology is a fact.
    Only bullets *within* an entry are reordered, most JD-relevant first (§14.3
    'relevance ordering' is what the strength score rewards).
    """
    candidates = candidates or {}
    out_entries: list[dict] = []
    results: list[BulletResult] = []

    for entry in entries:
        tailored_bullets = []
        for bullet in entry.get("bullets", []):
            res = rewrite_bullet(bullet, summary, cli, job_id,
                                 candidate=candidates.get(bullet.get("id", "")))
            results.append(res)
            tailored_bullets.append({**bullet, "text": res.final,
                                     "_relevance": relevance(bullet, requirements)})

        tailored_bullets.sort(key=lambda b: b["_relevance"], reverse=True)
        for b in tailored_bullets:
            b.pop("_relevance", None)
        out_entries.append({**entry, "bullets": tailored_bullets})

    return out_entries, results


def _all_bullets(resume: dict, sections: tuple[str, ...]) -> list[dict]:
    return [b for section in sections for entry in resume.get(section) or []
            for b in entry.get("bullets", [])]


def tailor_resume(
    resume: dict,
    job: dict,
    requirements: dict | None,
    cli: ClaudeCLI,
    batch: bool = True,
) -> tuple[dict, list[BulletResult]]:
    from jobpilot.tailor.resume_builder import BULLET_SECTIONS

    summary = jd_summary(job, requirements)
    tailored = dict(resume)
    all_results: list[BulletResult] = []

    # One pass over every bullet in the resume, then gate them individually.
    candidates: dict[str, str] = {}
    if batch:
        candidates = batch_candidates(_all_bullets(resume, BULLET_SECTIONS), summary, cli)

    for section in BULLET_SECTIONS:
        if resume.get(section):
            entries, results = tailor_section(resume[section], summary, requirements, cli,
                                              job.get("id"), candidates)
            tailored[section] = entries
            all_results.extend(results)

    return tailored, all_results
