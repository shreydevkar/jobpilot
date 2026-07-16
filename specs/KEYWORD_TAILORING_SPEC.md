# JobPilot — Keyword-Aware Tailoring (ATS Optimization)

Extends the tailoring pipeline to explicitly optimize for keyword coverage against the JD. Addresses ATS-driven silent rejections. Does not weaken the fabrication guardrails in §11 of the main PLAN — every keyword must trace to something real in `resume_base.json`.

## Problem statement

Current tailoring rewrites individual bullets to "emphasize JD-relevant skills" but has no explicit measurement of how well the tailored resume covers the JD's keyword surface. ATS systems (Workday, Taleo, iCIMS, Greenhouse's built-in filters) score resumes on term overlap before a human sees them. Rejections come silently, before any conversation.

Goal: measure keyword coverage explicitly, optimize for it aggressively where legitimate, and refuse to submit resumes below a coverage threshold.

## What to change

### 1. New pipeline step: `extract_keywords.py`

Add `src/jobpilot/tailor/extract_keywords.py`. Runs after `requirements_extractor.py` but before `bullet_rewriter.py`.

For each job, extract a structured keyword profile from the JD using a new prompt template `llm/prompts/extract_keywords.j2`:

```
You are extracting the exact keywords an ATS system would look for in this job description.
Return valid JSON only, no prose, no fences. Schema:

{
  "must_have_keywords": ["term", ...],       // technologies/tools mentioned as required
  "important_keywords":  ["term", ...],      // strong signal terms — methodologies, domains, frameworks
  "nice_to_have_keywords": ["term", ...],    // bonus mentions
  "ats_phrases": ["phrase", ...],            // literal phrases ATS often matches (e.g. "Bachelor's degree in Computer Science", "5+ years experience")
  "synonyms": {                              // JD's phrasing → equivalent phrasings ATS might also accept
    "deep learning frameworks": ["PyTorch", "TensorFlow", "JAX"],
    ...
  }
}

Rules:
- Use the JD's exact casing and phrasing. "Node.js" not "nodejs". "React" not "ReactJS" unless the JD says ReactJS.
- Do not invent keywords not present in the JD.
- must_have_keywords should be terms the JD explicitly requires or lists as required. Not "nice to have."
- ats_phrases are literal multi-word strings that appear in the JD verbatim — degree requirements, years of experience, certifications.

Job description:
---
{{ job_description }}
---
```

Store the result in a new DB table:

```sql
CREATE TABLE IF NOT EXISTS keyword_profiles (
    job_id           INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    must_have        TEXT NOT NULL,           -- JSON array
    important        TEXT NOT NULL,           -- JSON array
    nice_to_have     TEXT NOT NULL,           -- JSON array
    ats_phrases      TEXT NOT NULL,           -- JSON array
    synonyms         TEXT NOT NULL,           -- JSON object
    extracted_at     TEXT NOT NULL
);
```

Cache by JD hash — same JD, same keywords, no repeated CLI calls.

### 2. Bullet selection prioritization

Before rewriting, `bullet_rewriter.py` should first *select* which bullets to keep based on keyword overlap with the target job's `keyword_profiles` row.

Selection algorithm:

1. For each bullet in `resume_base.json`, compute a `raw_coverage_score`:
   - +3 for each `must_have_keyword` present (case-insensitive, whole word)
   - +2 for each `important_keyword` present
   - +1 for each `nice_to_have_keyword` present
   - +2 for each synonym match (the bullet contains a term listed under `synonyms.<jd_phrase>`)
2. Rank bullets within each experience/project by `raw_coverage_score` descending.
3. Within each section, prefer higher-scoring bullets over lower-scoring ones.
4. Never drop the top bullet from any experience or project — the resume must still tell the story of what you did, not just look good to ATS.
5. Cap total bullets at what fits on one page (existing constraint from resume builder).

### 3. Update `tailor_bullet.j2`

Extend the existing bullet rewrite prompt to be keyword-aware:

```
You are rewriting a resume bullet to increase keyword alignment with a specific job description.

RULES YOU MUST NOT VIOLATE:
- Do not invent facts. The candidate did what the original bullet says they did.
- Do not add skills, tools, frameworks, languages, or metrics not present in the original bullet.
- Do not change dates, companies, or job titles.
- You MAY substitute the JD's exact phrasing for equivalent terms in the original.
    Example: original says "used ML models", JD says "machine learning pipelines" — you may rewrite to use "machine learning."
    Example: original says "Python scripts", JD says "Python 3" — you may keep "Python" as-is; do NOT upgrade to "Python 3" unless the original bullet said Python 3.
- You MAY reorder the sentence to lead with the JD-aligned term.
- Keep length within ±10 words of original.

JD-critical keywords to prefer if genuinely present in the original bullet:
{{ must_have_keywords_json }}

JD synonyms (if the original bullet mentions any value here, replace it with the corresponding key):
{{ synonyms_json }}

Original bullet:
{{ original_bullet }}

Return only the rewritten bullet. No explanation, no quotes.
```

Note the explicit "genuinely present" language. The bullet rewriter is not allowed to introduce a keyword just because it's on the JD's list — it can only lead with, reorder to emphasize, or substitute phrasing for terms that already have a truthful basis in the bullet.

### 4. Skills section reordering

`resume_builder.py` currently renders the Skills section in whatever order `resume_base.json` lists them. Update to reorder per-job:

- Within each skills category (`languages`, `libraries`, `domains`), sort so that terms appearing in the job's `must_have_keywords` or `important_keywords` come first.
- Preserve the `strong` vs `working` split — don't promote a `working` skill above a `strong` skill just because the JD mentions it.
- If a JD-relevant skill isn't in `resume_base.json` at all, do NOT add it. Log to `logs/missing_keywords.jsonl` for my review — that's a signal I might want to update `resume_base.json` if the skill is actually one I have.

### 5. Coverage scoring: `keyword_coverage.py`

Add `src/jobpilot/tailor/keyword_coverage.py`. After the tailored docx is built but before it's written to disk, compute a `coverage_score`:

```python
def coverage_score(rendered_resume_text: str, profile: dict) -> dict:
    """
    Score 0.0-1.0 based on weighted keyword presence in the rendered resume.
    Weights: must_have=3, important=2, nice_to_have=1, ats_phrase=3.
    Synonyms count as half-credit toward the JD's original term.

    Returns:
        {
            "score": 0.0-1.0,
            "matched": {"must_have": [...], "important": [...], ...},
            "missed":  {"must_have": [...], "important": [...], ...},
            "weighted_total": float,
            "weighted_max": float,
        }
    """
    ...
```

Matching is case-insensitive, whole-word (regex `\b<term>\b`). Multi-word phrases require exact case-insensitive substring match.

### 6. Coverage threshold gate

Before writing the tailored docx to `resumes/generated/`:

- **coverage_score.score ≥ 0.70** → write file, mark application as `tailored`, log coverage stats.
- **0.50 ≤ score < 0.70** → write file, mark as `tailored_low_coverage`, surface a warning in the dashboard toast: *"Coverage 58%. Missing: [Kubernetes, Terraform, 5+ years experience]. Review before submitting."*
- **score < 0.50** → do NOT write file. Mark job as `poor_fit_keyword`. Surface in dashboard: *"Coverage 38%. This job likely isn't a match. Missing 6 of 8 must-haves."* This is a feature, not a failure — the tool is telling me not to waste a submission.

The threshold is deliberate: below 50%, no amount of tailoring will save an application from ATS rejection, and I'm better off spending the cycle on a better-fit role.

### 7. Dashboard integration

Job Detail page (§14 of main PLAN) gets a new section: **Keyword Alignment**.

- Show matched keywords in green, missed in red, grouped by category.
- Below the fit-score breakdown, show a "Keyword Coverage" bar (colored red < 50, yellow 50–70, green ≥ 70).
- After tailoring, the coverage number and missed-keyword list appear next to the download link.
- Add a `Copy missed keywords` button — if I know the missed skill is one I actually have but didn't put in `resume_base.json`, I can fix the base resume and re-tailor.

### 8. Missing-keyword feedback loop

Weekly: `jobpilot report` should include a section *"Frequently missed keywords across your applications"* — aggregate all `logs/missing_keywords.jsonl` entries from the past 7 days, count occurrences, and show the top 20. If "Kubernetes" shows up as a miss 30 times and I actually know it, that's a strong signal to update my base resume.

## What NOT to do

- Do not add keywords to bullets that aren't backed by the original. This is the fabrication guardrail. It supersedes any coverage target.
- Do not attempt to game the ATS by inserting invisible text (white font, hidden characters, keyword stuffing in metadata). Some ATS parse this and flag it as fraud.
- Do not lower the coverage threshold to make more resumes generate. If coverage is low, the tool is correctly telling me the job is a bad fit.
- Do not remove the `quality_check.py` fabrication check from §11 of the main PLAN. The keyword optimizer runs *before* the fabrication check; both must pass.
- Do not use the JD text directly as a source of skills for `resume_base.json` — the base resume is my ground truth and only I can edit it.

## Exit criteria for this change

- `pytest tests/test_extract_keywords.py tests/test_keyword_coverage.py tests/test_bullet_rewriter.py -v` passes.
- Running `jobpilot tailor <stripe_full_stack_job_id>` produces:
  - A `keyword_profiles` row in the DB
  - A coverage score visible in the dashboard
  - A tailored docx (assuming coverage ≥ 0.50) with reordered skills, keyword-aligned bullet rewrites, and no fabricated terms
- Fabrication injection test: manually add a fake "Kubernetes" reference to the `tailor_bullet.j2` context; the rewritten bullet must NOT include it. `quality_check.py` must reject it.
- Coverage report for the last 10 jobs I tailored, side-by-side with old (pre-change) tailoring. Show me the delta.
