"""Deterministic track routing: title keywords -> swe | ds | finance | other."""

from __future__ import annotations

DS_KEYWORDS = (
    "data scientist", "data science", "machine learning", "ml engineer",
    "applied scientist", "data analyst", "ai engineer", "deep learning",
    "research scientist", "nlp",
)
FINANCE_KEYWORDS = (
    "finance", "financial analyst", "quantitative", "quant ", "quant,",
    "trader", "trading", "investment", "energy analyst", "banking",
)
SWE_KEYWORDS = (
    "software engineer", "software developer", "swe", "backend", "back-end",
    "frontend", "front-end", "full stack", "fullstack", "full-stack",
    "platform engineer", "infrastructure engineer", "systems engineer",
    "developer", "web engineer", "mobile engineer", "devops", "site reliability",
    "engineer",  # last: generic fallback so "Simulation Engineer" lands in swe
)


def route(title: str) -> str:
    lowered = f" {title.lower()} "
    if any(k in lowered for k in DS_KEYWORDS):
        return "ds"
    if any(k in lowered for k in FINANCE_KEYWORDS):
        return "finance"
    if any(k in lowered for k in SWE_KEYWORDS):
        return "swe"
    return "other"
