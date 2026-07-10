"""Pydantic models mirroring the SQLite schema (PLAN.md §7)."""

from __future__ import annotations

from pydantic import BaseModel


class Job(BaseModel):
    id: int | None = None
    source: str
    external_id: str
    company: str
    title: str
    location: str | None = None
    remote: bool = False
    url: str
    description: str | None = None
    posted_at: str | None = None  # ISO8601
    ingested_at: str | None = None
    sponsorship_status: str | None = None  # 'sponsors' | 'no_sponsorship' | 'unknown'
    track: str | None = None  # 'swe' | 'ds' | 'finance' | 'other'
    fit_score: float | None = None
    fit_reasoning: str | None = None


class Application(BaseModel):
    id: int | None = None
    job_id: int
    status: str
    resume_path: str | None = None
    cover_letter_path: str | None = None
    submitted_at: str | None = None
    last_updated: str
    notes: str | None = None


class ResumeVariant(BaseModel):
    job_id: int
    track: str
    path: str
    created_at: str
