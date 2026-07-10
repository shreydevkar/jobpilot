"""Sponsorship classification: heuristic first, claude CLI only on ambiguity (PLAN.md §10).

Any CLI classification that differs from the heuristic's answer is logged to
logs/sponsorship_flips.jsonl for spot-checking (§11 prompt-injection defense).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from jobpilot.llm import ClaudeCLI, render_prompt

LOGS_DIR = Path(__file__).resolve().parents[3] / "logs"

NO_SPONSORSHIP_PHRASES = (
    "without sponsorship",
    "without the need for sponsorship",
    "not sponsor",
    "cannot sponsor",
    "unable to sponsor",
    "no sponsorship",
    "will not sponsor",
    "not offer sponsorship",
    "not provide sponsorship",
    "not offer visa",
    "not provide visa",
    "no visa sponsorship",
    "us citizenship required",
    "u.s. citizenship required",
    "must be a us citizen",
    "must be a u.s. citizen",
    "citizens only",
    "security clearance",  # clearance requires citizenship
)

SPONSORS_PHRASES = (
    "sponsorship available",
    "sponsorship is available",
    "will sponsor",
    "visa sponsorship offered",
    "offer visa sponsorship",
    "offers visa sponsorship",
    "provide visa sponsorship",
    "provides visa sponsorship",
    "h-1b sponsorship",
    "h1b sponsorship",
    "support work visas",
    "support visa",
    "immigration sponsorship",
)

VALID = {"sponsors", "no_sponsorship", "unknown"}


def classify_heuristic(description: str) -> str | None:
    """Phrase-list pass. Returns a status, or None meaning 'ambiguous, ask the LLM'."""
    lowered = description.lower()
    # no_sponsorship phrases win ties: "we offer visa sponsorship... except roles
    # requiring citizenship" is rare, but a false 'sponsors' wastes an application.
    if any(p in lowered for p in NO_SPONSORSHIP_PHRASES):
        return "no_sponsorship"
    if any(p in lowered for p in SPONSORS_PHRASES):
        return "sponsors"
    return None


def classify(description: str | None, cli: ClaudeCLI, job_id: int | None = None) -> str:
    """Full pipeline: heuristic, then claude CLI (fast tier) on ambiguity."""
    if not description:
        return "unknown"
    heuristic = classify_heuristic(description)
    if heuristic is not None:
        return heuristic

    prompt = render_prompt("classify_sponsorship", job_description=description)
    answer = cli.ask(prompt, tier="fast").strip().strip('"').lower()
    status = answer if answer in VALID else "unknown"
    if status != "unknown":
        # Heuristic said ambiguous but the LLM committed — log for spot-checks.
        _log_flip(job_id, heuristic_said="unknown", cli_said=status, response=answer)
    return status


def _log_flip(job_id: int | None, heuristic_said: str, cli_said: str, response: str) -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    entry = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "job_id": job_id,
        "heuristic": heuristic_said,
        "cli": cli_said,
        "response": response[:500],
    }
    with open(LOGS_DIR / "sponsorship_flips.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
