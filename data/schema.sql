-- Canonical schema for jobs.db (PLAN.md §7). Idempotent: safe to re-run.

CREATE TABLE IF NOT EXISTS jobs (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    source             TEXT NOT NULL,                 -- 'github_repos', 'greenhouse', 'tesla', etc.
    external_id        TEXT NOT NULL,                 -- source-specific unique id
    company            TEXT NOT NULL,
    title              TEXT NOT NULL,
    location           TEXT,
    remote             INTEGER DEFAULT 0,             -- 0/1
    url                TEXT NOT NULL,
    description        TEXT,                          -- full JD text
    posted_at          TEXT,                          -- ISO8601
    ingested_at        TEXT NOT NULL,
    sponsorship_status TEXT,                          -- 'sponsors' | 'no_sponsorship' | 'unknown'
    track              TEXT,                          -- 'swe' | 'ds' | 'finance' | 'other'
    fit_score          REAL,                          -- 0.0 - 100.0
    fit_reasoning      TEXT,                          -- explanation of score
    deadline           TEXT,                          -- ISO8601, when the JD states one
    dismissed          INTEGER DEFAULT 0,             -- 0/1, soft-hide from lists
    seniority_level    TEXT,                          -- extracted from the JD
    years_experience   INTEGER,                       -- extracted from the JD
    analyzed_at        TEXT,                          -- when the LLM last read this JD
    UNIQUE(source, external_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(fit_score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_sponsorship ON jobs(sponsorship_status);
CREATE INDEX IF NOT EXISTS idx_jobs_track ON jobs(track);

CREATE TABLE IF NOT EXISTS requirements (
    job_id       INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,                       -- 'must_have' | 'nice_to_have' | 'disqualifier'
    text         TEXT NOT NULL,
    category     TEXT                                 -- 'skill' | 'experience' | 'education' | 'auth'
);

CREATE TABLE IF NOT EXISTS applications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL REFERENCES jobs(id),
    status          TEXT NOT NULL,                    -- 'queued' | 'tailored' | 'prefilled' | 'submitted' | 'rejected' | 'oa' | 'phone' | 'onsite' | 'offer' | 'ghosted'
    resume_path     TEXT,
    cover_letter_path TEXT,
    submitted_at    TEXT,
    last_updated    TEXT NOT NULL,
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS llm_cache (
    prompt_hash  TEXT PRIMARY KEY,                    -- SHA256(rendered_prompt + model_tier)
    model_tier   TEXT NOT NULL,                       -- 'fast' | 'default' (what we control via --model)
    response     TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

-- The ATS keyword surface of a JD (specs/KEYWORD_TAILORING_SPEC.md §1).
-- jd_hash keys the cache: a JD that hasn't changed is never re-extracted.
CREATE TABLE IF NOT EXISTS keyword_profiles (
    job_id           INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    must_have        TEXT NOT NULL,                   -- JSON array
    important        TEXT NOT NULL,                   -- JSON array
    nice_to_have     TEXT NOT NULL,                   -- JSON array
    ats_phrases      TEXT NOT NULL,                   -- JSON array
    synonyms         TEXT NOT NULL,                   -- JSON object
    jd_hash          TEXT NOT NULL,                   -- SHA256 of the JD the keywords came from
    extracted_at     TEXT NOT NULL
);
