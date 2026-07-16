"""Gate every LLM-rewritten bullet before it can reach a docx (PLAN.md §11).

A rejected bullet falls back to the original text — never to a fabrication.
Rejections are appended to logs/tailoring_rejections.jsonl so prompt regressions
are visible.

The fabrication check is the important one. It works by tokenizing both strings
and asking: does the rewrite introduce a *skill-like* token the original never
had? Ordinary English words are ignored; the check targets technologies, tools,
and numbers, which is what a resume gets fabricated with.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

LOGS_DIR = Path(__file__).resolve().parents[3] / "logs"

MAX_LENGTH_RATIO = 1.25
MIN_LENGTH_RATIO = 0.75

# Known technology tokens; anything here appearing only in the rewrite is a
# fabrication regardless of how English-looking it is. Shared with
# tailor/answers.py, which applies the same test to open-ended answers.
TECH_TOKENS = {
    "python", "java", "javascript", "typescript", "c", "c++", "cpp", "go", "golang",
    "rust", "ruby", "scala", "kotlin", "swift", "php", "r", "matlab", "sql", "nosql",
    "react", "vue", "angular", "node", "django", "flask", "fastapi", "spring",
    "pandas", "numpy", "scipy", "pytorch", "tensorflow", "keras", "sklearn",
    "scikit-learn", "spark", "hadoop", "kafka", "airflow", "dbt", "snowflake",
    "postgres", "postgresql", "mysql", "mongodb", "redis", "elasticsearch",
    "docker", "kubernetes", "k8s", "terraform", "ansible", "jenkins", "aws", "gcp",
    "azure", "lambda", "s3", "ec2", "graphql", "grpc", "rest", "llm", "nlp",
    "excel", "vba", "tableau", "powerbi", "bloomberg", "capiq",
}

# Month names must end at a word boundary: a bare `(?:mar)[a-z]*` also swallows
# "market" and "decision", which then read as dates the rewrite must preserve.
# "may" is a common verb, so it only counts as a month when a day/year follows it.
_MONTH = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|jun(?:e)?|jul(?:y)?"
    r"|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_DATE_RE = re.compile(
    rf"\b(?:{_MONTH})\b\.?(?:\s*\d{{1,4}}\b)?"
    rf"|\bmay\b\.?\s*\d{{1,4}}\b"
    rf"|\b(?:19|20)\d{{2}}\b",
    re.IGNORECASE,
)
NUMBER_RE = re.compile(r"\b\d[\d,.]*%?\b|\$\d[\d,.]*[kmb]?\b", re.IGNORECASE)
_MARKDOWN_RE = re.compile(r"[*_`#]|^\s*[-•]\s|\[.*?\]\(.*?\)", re.MULTILINE)
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]*", re.IGNORECASE)


@dataclass
class CheckResult:
    ok: bool
    reasons: list[str]

    def __bool__(self) -> bool:
        return self.ok


def _tokens(text: str) -> set[str]:
    """Every token, plus the parts of any hyphenated compound.

    Both halves matter. Keeping the whole token preserves the tech names that
    legitimately contain a hyphen ('scikit-learn'). Adding the parts closes an
    evasion: without it, "Kubernetes-based platform" tokenizes to
    'kubernetes-based', which is not in TECH_TOKENS, and a fabricated Kubernetes
    walks straight through the check.
    """
    out: set[str] = set()
    for raw in _WORD_RE.findall(text):
        token = raw.lower().strip(".")
        if not token:
            continue
        out.add(token)
        if "-" in token:
            out.update(part for part in token.split("-") if part)
    return out


def _tech_tokens(text: str) -> set[str]:
    return {t for t in _tokens(text) if t in TECH_TOKENS}


def stated_skill_tokens(resume: dict) -> set[str]:
    """Tokens from the resume's skills section — the user's own stated claims.

    A rewrite that introduces one of these into a bullet is voicing a claim the
    resume already makes, not fabricating a new one. Everything else stays a
    fabrication: the JD wanting a term never makes it true of the candidate."""
    from jobpilot.textutil import flatten_skills

    out: set[str] = set()
    for group in (resume.get("skills") or {}).values():
        for item in flatten_skills(group):
            out |= _tokens(item)
    return out


def _dates(text: str) -> set[str]:
    return {" ".join(m.lower().rstrip(".").split()) for m in _DATE_RE.findall(text)}


def check_bullet(original: str, rewritten: str, allowed_terms: set[str] | None = None) -> CheckResult:
    reasons: list[str] = []

    if not rewritten.strip():
        return CheckResult(False, ["empty rewrite"])

    # 1. Fabrication: new technologies that weren't in the original. Terms the
    # user has stated in their skills section (`allowed_terms`) are exempt —
    # weaving an existing claim into a bullet is emphasis, not invention.
    invented = _tech_tokens(rewritten) - _tech_tokens(original) - (allowed_terms or set())
    if invented:
        reasons.append(f"fabricated skills: {', '.join(sorted(invented))}")

    # 1b. Fabrication: new numbers/metrics.
    new_numbers = set(NUMBER_RE.findall(rewritten)) - set(NUMBER_RE.findall(original))
    if new_numbers:
        reasons.append(f"fabricated metrics: {', '.join(sorted(new_numbers))}")

    # 2. Length drift.
    orig_words = len(original.split())
    new_words = len(rewritten.split())
    if orig_words:
        ratio = new_words / orig_words
        if ratio > MAX_LENGTH_RATIO or ratio < MIN_LENGTH_RATIO:
            reasons.append(f"length ratio {ratio:.2f} outside [{MIN_LENGTH_RATIO}, {MAX_LENGTH_RATIO}]")

    # 3. Dates preserved.
    dropped_dates = _dates(original) - _dates(rewritten)
    if dropped_dates:
        reasons.append(f"dropped dates: {', '.join(sorted(dropped_dates))}")

    # 4. Formatting: plain prose only.
    if _MARKDOWN_RE.search(rewritten):
        reasons.append("markdown or bullet characters in output")
    if rewritten.strip() != rewritten:
        reasons.append("leading/trailing whitespace")

    return CheckResult(not reasons, reasons)


def check_placeholders(resume: dict) -> CheckResult:
    """Refuse to build a docx while resume_base.json still has TODO markers."""
    found: list[str] = []

    def walk(node, path="") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "_README":
                    continue
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str) and "TODO:" in node:
            found.append(path)

    walk(resume)
    if found:
        return CheckResult(False, [f"unfilled placeholder at {p}" for p in found[:8]])
    return CheckResult(True, [])


def log_rejection(job_id: int | None, bullet_id: str, original: str, rewritten: str, reasons: list[str]) -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    entry = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "job_id": job_id,
        "bullet_id": bullet_id,
        "reasons": reasons,
        "original": original,
        "rewritten": rewritten,
    }
    with open(LOGS_DIR / "tailoring_rejections.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
