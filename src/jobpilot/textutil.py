"""Shared text helpers used across ingest, score, and tailor."""

from __future__ import annotations

from bs4 import BeautifulSoup

MAX_DESCRIPTION_CHARS = 15_000


def flatten_skills(skills) -> list[str]:
    """Collect every leaf string from an arbitrarily nested skills structure.

    Both profile.yaml and resume_base.json group skills for human readability
    (`languages: {strong: [...], working: [...]}`). Group names are labels, not
    skills — only the leaves are matched against job requirements.
    """
    out: list[str] = []
    if isinstance(skills, dict):
        for value in skills.values():
            out.extend(flatten_skills(value))
    elif isinstance(skills, (list, tuple, set)):
        for value in skills:
            out.extend(flatten_skills(value))
    elif skills is not None:
        out.append(str(skills))
    return out


def html_to_text(markup: str, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    soup = BeautifulSoup(markup or "", "lxml")
    for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
        tag.decompose()
    main = soup.find("main") or soup.body or soup
    text = main.get_text(separator="\n")
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)[:limit]
