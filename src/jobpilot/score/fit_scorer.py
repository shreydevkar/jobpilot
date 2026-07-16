"""Deterministic weighted fit scoring (PLAN.md §8 scoring_weights.yaml).

Each component is 0.0-1.0; fit_score = 100 * sum(weight_i * component_i) using
the weights for the job's track. No LLM calls — the LLM's contribution is the
structured requirements extracted beforehand. fit_reasoning is a templated,
human-readable breakdown (shown on the dashboard's fit-breakdown panel).
"""

from __future__ import annotations

from jobpilot import eligibility

EXCLUSION_TITLE_WORDS = ("senior", "staff", "principal", "lead ", "manager", "director", "sr.", "sr ")
NEW_GRAD_TITLE_HINTS = ("new grad", "new college grad", "university grad", "early career",
                        "entry level", "entry-level", "campus", "graduate", " i,", " i ", " 1 ")

ENERGY_FINTECH_KEYWORDS = ("energy", "battery", "megapack", "grid", "solar", "storage", "renewable",
                           "fintech", "payments", "trading", "climate", "ev ", "charging")
ML_KEYWORDS = ("machine learning", "ml ", "llm", "deep learning", "nlp", "pytorch", "tensorflow",
               "recommendation", "computer vision", "ai ")
FINANCE_DOMAIN_KEYWORDS = ("project finance", "bess", "energy", "renewable", "infrastructure",
                           "power", "utility", "solar", "storage", "investment")

SPONSORSHIP_COMPONENT = {"sponsors": 1.0, "unknown": 0.6, "no_sponsorship": 0.0}


def _flatten_skills(skills: dict) -> list[str]:
    from jobpilot.textutil import flatten_skills

    return [s.lower() for s in flatten_skills(skills)]


def _skill_match(requirements: dict, my_skills: list[str]) -> tuple[float | None, list[str], list[str]]:
    """Weighted coverage of skill requirements: must-haves 1.0, nice-to-haves 0.5.
    Returns None for the score when the JD gave us no skill requirements at all —
    the component then drops out of the weighted sum instead of faking neutrality."""
    weighted = [(item["text"].lower(), 1.0) for item in requirements.get("must_have", [])
                if item.get("category") == "skill"]
    weighted += [(item["text"].lower(), 0.5) for item in requirements.get("nice_to_have", [])
                 if item.get("category") == "skill"]
    if not weighted:
        return None, [], []  # no signal
    matched, missing, got = 0.0, [], []
    for text, weight in weighted:
        if any(skill in text for skill in my_skills):
            matched += weight
            got.append(text)
        else:
            missing.append(text)
    return matched / sum(w for _, w in weighted), got, missing


def _seniority_match(requirements: dict, title: str) -> float:
    level = requirements.get("seniority_level")
    if level in ("intern", "new_grad", "junior"):
        return 1.0
    if level == "mid":
        return 0.5
    if level in ("senior", "staff", "principal"):
        return 0.0
    years = requirements.get("years_experience_required")
    if years is not None:
        return 1.0 if years <= 1 else (0.7 if years == 2 else 0.3)
    lowered = title.lower()
    if any(w in lowered for w in EXCLUSION_TITLE_WORDS):
        return 0.0
    if any(h in lowered for h in NEW_GRAD_TITLE_HINTS):
        return 1.0
    return 0.6


def _match_location(location_str: str, locations: dict) -> str | None:
    """Case-insensitive match against city names and aliases; returns the canonical
    city key. Priority: exact on city key > exact on alias > substring on alias.

    The two passes are deliberate and must not be collapsed into one
    substring-first pass: a job in "New York" would then be captured by whichever
    alias happened to be a substring of it first.
    """
    loc_lower = location_str.strip().lower()

    for city, entry in locations.items():
        if city.lower() == loc_lower:
            return city
        for alias in entry.get("aliases", []):
            if str(alias).lower() == loc_lower:
                return city

    # Pass 2: substring — handles "San Francisco, CA (Hybrid)" and friends.
    for city, entry in locations.items():
        for alias in entry.get("aliases", []):
            if str(alias).lower() in loc_lower:
                return city

    return None


def _tier_for(city: str, entry: dict, track: str | None) -> float:
    track_key = track if track in ("swe", "ds", "finance") else "default"
    return float(entry.get(track_key, entry["default"]))


def location_match(job: dict, tiers: dict) -> float:
    """0.0-1.0 from the tiered, track-aware weights in config/location_tiers.yaml.

    A remote job takes the better of its Remote tier and its city tier: a remote
    role listed in New York is still a New York role, and a remote role in a city
    that isn't in the table shouldn't collapse to fallback just for being remote.
    """
    locations = tiers["locations"]
    fallback = float(tiers["fallback_tier"])
    track = job.get("track")

    city_tier: float | None = None
    location = job.get("location")
    if location:
        matched = _match_location(location, locations)
        if matched:
            city_tier = _tier_for(matched, locations[matched], track)

    if job.get("remote"):
        remote_entry = locations.get("Remote")
        remote_tier = _tier_for("Remote", remote_entry, track) if remote_entry else fallback
        return max(remote_tier, city_tier) if city_tier is not None else remote_tier

    return city_tier if city_tier is not None else fallback


def _keyword_component(text: str, keywords: tuple[str, ...]) -> float:
    lowered = text.lower()
    hits = sum(1 for k in keywords if k in lowered)
    return min(1.0, hits / 3)  # 3+ domain keyword hits = full credit


def score_job(job: dict, requirements: dict, profile: dict, weights_by_track: dict,
              location_tiers: dict) -> tuple[float, str]:
    """Returns (fit_score 0-100, fit_reasoning)."""
    track = job.get("track") or "swe"
    weights: dict = weights_by_track.get(track) or weights_by_track.get("swe", {})
    my_skills = _flatten_skills(profile.get("skills", {}))
    text = f"{job.get('title', '')}\n{job.get('description') or ''}"

    skill, got, missing = _skill_match(requirements, my_skills)
    components = {
        "skill_match": skill,
        "seniority_match": _seniority_match(requirements, job.get("title", "")),
        "sponsorship_match": SPONSORSHIP_COMPONENT.get(job.get("sponsorship_status") or "unknown", 0.6),
        "location_match": location_match(job, location_tiers),
        "domain_bonus": _keyword_component(text, ENERGY_FINTECH_KEYWORDS),
        "ml_project_relevance": _keyword_component(text, ML_KEYWORDS),
        "domain_match": _keyword_component(text, FINANCE_DOMAIN_KEYWORDS),
    }

    # Components without signal (value None) drop out of numerator AND
    # denominator: a missing JD shouldn't crater a strong title match, and a
    # fake-neutral 0.5 compresses every score below the useful range.
    numerator, denominator = 0.0, 0.0
    for name, weight in weights.items():
        value = components.get(name)
        if value is None or weight == 0:
            continue
        numerator += weight * value
        denominator += weight
    fit = round(100 * numerator / denominator, 1) if denominator > 0 else 0.0

    # A knockout caps the score. Without this the ranking surfaces PhD-only and
    # senior roles at the top, and you only learn they're futile at tailoring time.
    failures = eligibility.check(job, requirements, profile)
    fit = eligibility.cap(fit, failures)

    lines = [f"track={track}"]
    for failure in failures:
        lines.append(f"KNOCKOUT — {failure}")
    for name, weight in weights.items():
        if name not in components:
            continue
        value = components[name]
        if value is None:
            lines.append(f"{name}: no signal (excluded)")
        else:
            lines.append(f"{name}: {value:.2f} x {weight:.2f} = {value * weight:.3f}")
    if denominator > 0 and denominator < 0.999:
        lines.append(f"(renormalized over {denominator:.2f} of total weight)")
    if got:
        lines.append("matched skills: " + "; ".join(sorted(got)[:6]))
    if missing:
        lines.append("missing skills: " + "; ".join(sorted(missing)[:6]))
    if not (requirements.get("must_have") or requirements.get("nice_to_have")):
        if job.get("description"):
            lines.append("(low confidence — no requirements could be extracted from the JD)")
        else:
            lines.append("(low confidence — no JD text available, scored on title/location only)")
    return fit, "\n".join(lines)
