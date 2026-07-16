"""Loads YAML configs.

Secrets hygiene (PLAN.md §2): config load errors must never leak file contents,
values, or stack traces that could contain PII. Errors say which file failed
and nothing more.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"

log = logging.getLogger(__name__)

# Tracks track_router can emit. A location entry may carry a per-track override
# for any of these; anything else in the file is a typo, not a feature.
VALID_TRACKS = ("swe", "ds", "finance", "other")


class ConfigError(RuntimeError):
    """Raised with a redacted, contents-free message."""


def _load_yaml(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path.name}") from None
    except Exception:
        # Deliberately swallow the original exception: YAML parse errors quote
        # the offending line, which for profile.yaml is PII.
        raise ConfigError(f"failed to load {path.name}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"failed to load {path.name}")
    return data


def load_profile() -> dict:
    return _load_yaml(CONFIG_DIR / "profile.yaml")


def load_sources() -> dict:
    data = _load_yaml(CONFIG_DIR / "sources.yaml")
    sources = data.get("sources")
    if not isinstance(sources, dict):
        raise ConfigError("sources.yaml has no 'sources' mapping")
    return sources


def load_scoring_weights() -> dict:
    return _load_yaml(CONFIG_DIR / "scoring_weights.yaml")


def _validate_location_tiers(data: dict) -> dict:
    """Fail loudly on a malformed tier table.

    Unlike profile.yaml this file holds no PII, so errors can name the offending
    key — a silently-ignored typo here would quietly mis-rank the whole queue.
    """
    fallback = data.get("fallback_tier")
    if not isinstance(fallback, (int, float)) or isinstance(fallback, bool) or not 0.0 <= fallback <= 1.0:
        raise ConfigError("location_tiers.yaml: fallback_tier must be a number 0.0-1.0")

    locations = data.get("locations")
    if not isinstance(locations, dict) or not locations:
        raise ConfigError("location_tiers.yaml: 'locations' must be a non-empty mapping")

    seen_aliases: dict[str, str] = {}
    for city, entry in locations.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"location_tiers.yaml: '{city}' must be a mapping")
        if "default" not in entry:
            raise ConfigError(f"location_tiers.yaml: '{city}' has no 'default' key")

        for key, value in entry.items():
            if key == "aliases":
                continue
            if key != "default" and key not in VALID_TRACKS:
                raise ConfigError(
                    f"location_tiers.yaml: '{city}.{key}' is not a valid track "
                    f"(expected one of {', '.join(VALID_TRACKS)})"
                )
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0.0 <= value <= 1.0:
                raise ConfigError(f"location_tiers.yaml: '{city}.{key}' must be a number 0.0-1.0")

        aliases = entry.get("aliases") or []
        if not isinstance(aliases, list):
            raise ConfigError(f"location_tiers.yaml: '{city}.aliases' must be a list")
        for alias in aliases:
            lowered = str(alias).strip().lower()
            owner = seen_aliases.get(lowered)
            # A shared alias isn't fatal — first match wins, deterministically —
            # but it means one of the two cities can never be reached by it.
            if owner and owner != city:
                log.warning(
                    "location_tiers.yaml: alias %r is claimed by both %r and %r; %r wins",
                    alias, owner, city, owner,
                )
            else:
                seen_aliases[lowered] = city

    return data


def load_location_tiers() -> dict:
    """Track-aware location weights (config/location_tiers.yaml)."""
    return _validate_location_tiers(_load_yaml(CONFIG_DIR / "location_tiers.yaml"))


def load_voice() -> dict:
    """Voice grounding for open-ended application answers.

    The one config we deliberately send to the model: it is the only source of
    conviction a generated answer has. Absent file returns {} — every other
    feature keeps working without it, and answers.py raises its own error.
    """
    path = CONFIG_DIR / "voice.yaml"
    if not path.exists():
        return {}
    return _load_yaml(path)
