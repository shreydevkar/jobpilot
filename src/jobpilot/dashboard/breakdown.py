"""Parse the `fit_reasoning` text written by fit_scorer back into table rows.

fit_scorer emits a stable, line-oriented format:

    track=swe
    skill_match: 0.50 x 0.35 = 0.175
    location_match: no signal (excluded)
    (renormalized over 0.85 of total weight)
    matched skills: python; sql
"""

from __future__ import annotations

import re

_COMPONENT = re.compile(r"^(\w+):\s+([0-9.]+)\s+x\s+([0-9.]+)\s+=\s+([0-9.]+)$")
_NO_SIGNAL = re.compile(r"^(\w+):\s+no signal")


def parse(fit_reasoning: str | None) -> tuple[list[dict], list[str]]:
    """Returns (breakdown_rows, notes)."""
    if not fit_reasoning:
        return [], []

    rows: list[dict] = []
    notes: list[str] = []
    for line in fit_reasoning.splitlines():
        line = line.strip()
        if not line or line.startswith("track="):
            continue

        m = _COMPONENT.match(line)
        if m:
            rows.append({
                "name": m.group(1),
                "value": m.group(2),
                "weight": m.group(3),
                "contribution": m.group(4),
                "excluded": False,
            })
            continue

        m = _NO_SIGNAL.match(line)
        if m:
            rows.append({"name": m.group(1), "excluded": True})
            continue

        notes.append(line)
    return rows, notes
