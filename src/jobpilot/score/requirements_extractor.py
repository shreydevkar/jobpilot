"""JD text -> structured requirements via claude CLI (fast tier), stored in the
requirements table (PLAN.md §7, §10)."""

from __future__ import annotations

import sqlite3

from jobpilot.llm import ClaudeCLI, render_prompt

VALID_KINDS = ("must_have", "nice_to_have", "disqualifiers")
KIND_TO_ROW = {"must_have": "must_have", "nice_to_have": "nice_to_have", "disqualifiers": "disqualifier"}
VALID_CATEGORIES = {"skill", "experience", "education", "auth"}
VALID_SENIORITY = {"intern", "new_grad", "junior", "mid", "senior", "staff", "principal"}


def extract(description: str, cli: ClaudeCLI) -> dict:
    """Returns {'must_have': [...], 'nice_to_have': [...], 'disqualifiers': [...],
    'years_experience_required': int|None, 'seniority_level': str|None}."""
    prompt = render_prompt("extract_requirements", job_description=description)
    raw = cli.ask_json(prompt, tier="fast")
    if not isinstance(raw, dict):
        raw = {}

    result: dict = {}
    for kind in VALID_KINDS:
        items = []
        for item in raw.get(kind) or []:
            if isinstance(item, dict) and item.get("text"):
                category = item.get("category")
                items.append({
                    "text": str(item["text"])[:500],
                    "category": category if category in VALID_CATEGORIES else None,
                })
        result[kind] = items

    years = raw.get("years_experience_required")
    result["years_experience_required"] = int(years) if isinstance(years, (int, float)) else None
    seniority = raw.get("seniority_level")
    result["seniority_level"] = seniority if seniority in VALID_SENIORITY else None
    return result


def store(conn: sqlite3.Connection, job_id: int, requirements: dict) -> None:
    """Replace this job's requirement rows (idempotent re-score)."""
    conn.execute("DELETE FROM requirements WHERE job_id = ?", (job_id,))
    for kind in VALID_KINDS:
        for item in requirements.get(kind, []):
            conn.execute(
                "INSERT INTO requirements (job_id, kind, text, category) VALUES (?, ?, ?, ?)",
                (job_id, KIND_TO_ROW[kind], item["text"], item["category"]),
            )
