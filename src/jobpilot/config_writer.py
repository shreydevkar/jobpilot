"""Write YAML configs back to disk with a timestamped backup (PLAN.md §14.1).

Only whitelisted keys are writable. The settings form must never be able to
inject arbitrary structure into profile.yaml — it holds PII and drives scoring.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

import yaml

from jobpilot.config import CONFIG_DIR, ConfigError, load_profile, load_sources

PROFILE_SCALAR_KEYS = ("name", "email", "phone", "location", "linkedin", "github", "portfolio")
PROFILE_LIST_KEYS = ("preferred_locations", "exclusions", "tracks")


def _backup(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_suffix(path.suffix + f".{stamp}.bak")
    shutil.copy2(path, backup)
    return backup


def _atomic_write(path: Path, data: dict) -> None:
    """Write to a temp file then replace, so a crash can't truncate the config."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(path)


def update_profile(updates: dict) -> Path:
    """Merge whitelisted keys into profile.yaml. Unknown keys are ignored."""
    path = CONFIG_DIR / "profile.yaml"
    current = load_profile()

    for key in PROFILE_SCALAR_KEYS:
        if key in updates:
            value = (updates[key] or "").strip()
            current[key] = value or None
    for key in PROFILE_LIST_KEYS:
        if key in updates:
            current[key] = [v.strip() for v in updates[key] if v and v.strip()]

    if "requires_sponsorship" in updates:
        visa = current.setdefault("visa", {})
        visa["requires_sponsorship"] = bool(updates["requires_sponsorship"])

    if not current.get("name") or not current.get("email"):
        raise ConfigError("name and email are required")

    _backup(path)
    _atomic_write(path, current)
    return path


def update_sources(enabled: dict[str, bool], companies: dict[str, list[str]] | None = None) -> Path:
    """Toggle ingesters and edit their company lists."""
    path = CONFIG_DIR / "sources.yaml"
    sources = load_sources()

    for name, is_enabled in enabled.items():
        if name in sources:
            sources[name]["enabled"] = bool(is_enabled)

    for name, company_list in (companies or {}).items():
        if name in sources and "companies" in sources[name]:
            sources[name]["companies"] = [c.strip() for c in company_list if c and c.strip()]

    _backup(path)
    _atomic_write(path, {"sources": sources})
    return path


def update_scoring_weights(weights: dict[str, dict[str, float]]) -> Path:
    """Weights must sum to ~1.0 per track, or scores stop being comparable."""
    path = CONFIG_DIR / "scoring_weights.yaml"
    for track, factors in weights.items():
        total = sum(factors.values())
        if abs(total - 1.0) > 0.01:
            raise ConfigError(f"weights for '{track}' sum to {total:.2f}, must be 1.00")

    _backup(path)
    _atomic_write(path, weights)
    return path
