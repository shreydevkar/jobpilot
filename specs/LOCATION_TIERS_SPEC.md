# JobPilot — Tiered Location Weighting

Adds track-aware, tiered location scoring to `fit_scorer.location_match()`. Replaces the current binary "is in preferred_locations" check with a per-location, per-track weight sourced from a new config file.

## What to change

### 1. New config file: `config/location_tiers.yaml`

Add the file (shipped alongside this spec). Do not edit the values without asking me — the tier assignments reflect real market realities for my specific profile (F-1, energy + finance + CS, sub-3.0 GPA), not generic city popularity.

### 2. Update `config.py`

Load `location_tiers.yaml` at startup alongside `profile.yaml`, `sources.yaml`, and `scoring_weights.yaml`. Expose it as `Config.location_tiers`. Validate that:

- `fallback_tier` is a float 0.0–1.0
- Every `locations[city]` has a `default` key
- Every non-default key inside a location matches a valid track (`swe`, `ds`, `finance`, `other`)
- Aliases are unique across the file (log a warning if two cities share an alias)

### 3. Rewrite `fit_scorer.location_match()`

Current implementation is probably binary — replace with:

```python
def location_match(job: Job, tiers: dict) -> float:
    """
    Return 0.0–1.0 based on tiered location weighting.
    Track-aware: uses the job's inferred track to pick the right tier.
    """
    if not job.location:
        return tiers["fallback_tier"]

    matched_city = _match_location(job.location, tiers["locations"])
    if not matched_city:
        return tiers["fallback_tier"]

    entry = tiers["locations"][matched_city]
    track_key = job.track if job.track in ("swe", "ds", "finance") else "default"
    return entry.get(track_key, entry["default"])


def _match_location(location_str: str, locations: dict) -> str | None:
    """
    Case-insensitive substring match against city names and aliases.
    Returns the canonical city key from the config.
    Priority: exact match on city key > exact match on alias > substring match on alias.
    """
    loc_lower = location_str.strip().lower()

    # Pass 1: exact match on city key or alias
    for city, entry in locations.items():
        if city.lower() == loc_lower:
            return city
        for alias in entry.get("aliases", []):
            if alias.lower() == loc_lower:
                return city

    # Pass 2: substring match on any alias (handles "San Francisco, CA (Hybrid)" etc.)
    for city, entry in locations.items():
        for alias in entry.get("aliases", []):
            if alias.lower() in loc_lower:
                return city

    return None
```

**Do not** collapse the two-pass match into a single substring-first pass — a job posted in "New York" would then get matched by an alias for "Newark" or similar. Exact-first is important.

### 4. Update tests

Add `tests/test_location_match.py` covering:

- Tier 1 exact match (Chicago SWE → 0.9, Chicago finance → 1.0)
- Alias match ("NYC" → New York → 1.0)
- Substring match ("Boston, MA (Onsite)" → Boston → 1.0)
- Remote handling ("US Remote" → 0.9)
- Unknown location → `fallback_tier` (0.15)
- Missing track → uses `default`
- Case insensitivity

Use a small fixture `tiers` dict inline in the test — don't load the real config file in unit tests.

### 5. Deprecate `profile.yaml.preferred_locations`

The old `preferred_locations` list is redundant now. Two options:

- **Preferred**: remove it from `profile.yaml` entirely. Any code that references it (probably nothing after this change) should read `location_tiers.yaml` keys instead.
- **Acceptable**: leave it in but stop using it in scoring. Comment it out with `# superseded by config/location_tiers.yaml`.

Ask me which I want before removing.

### 6. Rescore after applying

After the change is merged and tested, run `jobpilot score --rescore-all`. Rankings across the queue will shift — this is expected and correct. Show me the top 20 diff (before/after) in your final message so I can sanity-check.

## What NOT to do

- Do not auto-add cities not in the file. If a job's location doesn't match, it should score `fallback_tier`. Silent expansion of the list defeats the point.
- Do not weight by cost of living, salary norms, or any factor beyond raw market fit for my profile. Those adjustments belong elsewhere (comp filter, not location match).
- Do not fetch geographic coordinates or use fuzzy string matching libraries (`fuzzywuzzy`, `rapidfuzz`, etc.). Substring match with curated aliases is intentional — it's predictable and debuggable.
- Do not add city entries with all-zero weights as a way to "explicitly reject" a location. Just omit them; `fallback_tier` handles it.

## Exit criteria for this change

- `pytest tests/test_location_match.py -v` passes.
- `jobpilot show <job_id>` on a Chicago finance role and a Chicago SWE role shows different `location_match` contributions in the fit breakdown.
- `jobpilot show <job_id>` on a Nice role returns 0.25, not 0.0.
- Top 20 rankings diff surfaced for my review.
