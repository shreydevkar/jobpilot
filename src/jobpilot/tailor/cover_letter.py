"""Cover letter generation (claude CLI, default tier).

Facts come only from resume_base.json and profile.yaml. Visa status is never
sent — it is neither the LLM's business nor the cover letter's (PLAN.md §2).
"""

from __future__ import annotations

import re
from pathlib import Path

from jobpilot.llm import ClaudeCLI, render_prompt
from jobpilot.tailor.resume_builder import GENERATED_DIR, slug
from jobpilot.textutil import flatten_skills

_MARKDOWN_RE = re.compile(r"[*_`#]|\[.*?\]\(.*?\)")
_PLACEHOLDER_RE = re.compile(r"\[[A-Za-z ]+\]")


class CoverLetterError(RuntimeError):
    pass


def _highlights(resume: dict, limit: int = 6) -> list[str]:
    out: list[str] = []
    for section in ("experience", "projects"):
        for entry in resume.get(section, []):
            for bullet in entry.get("bullets", [])[:2]:
                out.append(bullet["text"])
    return out[:limit]


def generate(resume: dict, job: dict, profile: dict, cli: ClaudeCLI) -> str:
    graduation = profile.get("graduation") or {}
    skills = flatten_skills(resume.get("skills") or {})

    prompt = render_prompt(
        "cover_letter",
        profile={
            "name": profile.get("name", resume["header"]["name"]),
            "school": graduation.get("school", ""),
            "degree": graduation.get("degree", ""),
            "graduation": str(graduation.get("date", "")),
        },
        highlights=_highlights(resume),
        skills=skills[:15],
        job={"title": job["title"], "company": job["company"],
             "description": (job.get("description") or "")[:6000]},
    )
    text = cli.ask(prompt, tier="default").strip()

    if _MARKDOWN_RE.search(text):
        text = _MARKDOWN_RE.sub("", text)
    if _PLACEHOLDER_RE.search(text):
        raise CoverLetterError("cover letter contains unfilled placeholders")
    if len(text.split()) > 400:
        raise CoverLetterError("cover letter too long")
    return text


def save(text: str, job: dict, base_dir: Path | None = None) -> Path:
    base_dir = base_dir or GENERATED_DIR
    path = base_dir / f"{job['id']}-{slug(job['company'])}-cover-letter.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path
