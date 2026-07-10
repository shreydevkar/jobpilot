"""Phase 2.5: analyze several JDs per claude CLI call.

One CLI invocation costs a subprocess spawn plus model warm-up regardless of
prompt size, so packing ~8 JDs into a call cuts wall-clock and quota usage
roughly 8x versus one-call-per-job. Falls back to per-job calls when a batch
response is malformed, so a single bad reply never poisons the whole batch.
"""

from __future__ import annotations

from jobpilot.llm import ClaudeCLI, render_prompt
from jobpilot.score.requirements_extractor import (
    VALID_CATEGORIES,
    VALID_KINDS,
    VALID_SENIORITY,
)
from jobpilot.score.sponsorship_classifier import VALID as VALID_SPONSORSHIP

# Sized so a packed prompt stays well inside claude_cli's call timeout. Bigger
# batches look cheaper but time out, and the per-job fallback then costs more.
DEFAULT_BATCH_SIZE = 6
MAX_JD_CHARS_IN_BATCH = 3_500


def _clean_items(raw: object) -> list[dict]:
    items = []
    for item in raw or []:
        if isinstance(item, dict) and item.get("text"):
            category = item.get("category")
            items.append({
                "text": str(item["text"])[:500],
                "category": category if category in VALID_CATEGORIES else None,
            })
    return items


def _normalize(entry: dict) -> dict:
    result: dict = {kind: _clean_items(entry.get(kind)) for kind in VALID_KINDS}
    years = entry.get("years_experience_required")
    result["years_experience_required"] = int(years) if isinstance(years, (int, float)) else None
    seniority = entry.get("seniority_level")
    result["seniority_level"] = seniority if seniority in VALID_SENIORITY else None
    sponsorship = entry.get("sponsorship")
    result["sponsorship"] = sponsorship if sponsorship in VALID_SPONSORSHIP else "unknown"
    return result


def analyze_batch(jobs: list[dict], cli: ClaudeCLI) -> list[dict | None]:
    """jobs: [{'title','company','description'}]. Returns one result per job,
    None where the model gave us nothing usable for that index."""
    if not jobs:
        return []
    payload = [
        {
            "title": j["title"],
            "company": j["company"],
            "description": (j["description"] or "")[:MAX_JD_CHARS_IN_BATCH],
        }
        for j in jobs
    ]
    prompt = render_prompt("batch_analyze", jobs=payload)
    raw = cli.ask_json(prompt, tier="fast")

    if not isinstance(raw, list):
        return [None] * len(jobs)

    # Index by the model's declared index, not list position: a dropped or
    # reordered element must not silently shift every downstream job's results.
    by_index: dict[int, dict] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("index")
        if isinstance(idx, int) and 0 <= idx < len(jobs) and idx not in by_index:
            by_index[idx] = _normalize(entry)

    return [by_index.get(i) for i in range(len(jobs))]


def chunk(items: list, size: int = DEFAULT_BATCH_SIZE) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]
