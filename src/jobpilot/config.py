"""Loads YAML configs.

Secrets hygiene (PLAN.md §2): config load errors must never leak file contents,
values, or stack traces that could contain PII. Errors say which file failed
and nothing more.
"""

from __future__ import annotations

from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"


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
