"""LLM response cache: SHA256(rendered_prompt + model_tier) -> response (PLAN.md §10).

Same JD -> same response -> no repeated CLI calls burning subscription usage.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone


def _key(prompt: str, tier: str) -> str:
    return hashlib.sha256(f"{prompt}{tier}".encode()).hexdigest()


def get(conn: sqlite3.Connection, prompt: str, tier: str) -> str | None:
    row = conn.execute(
        "SELECT response FROM llm_cache WHERE prompt_hash = ?", (_key(prompt, tier),)
    ).fetchone()
    return row["response"] if row else None


def put(conn: sqlite3.Connection, prompt: str, tier: str, response: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO llm_cache (prompt_hash, model_tier, response, created_at) "
        "VALUES (?, ?, ?, ?)",
        (
            _key(prompt, tier),
            tier,
            response,
            datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ),
    )
    conn.commit()
