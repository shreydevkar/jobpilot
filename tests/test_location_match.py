"""Tiered, track-aware location weighting (specs/LOCATION_TIERS_SPEC.md).

The fixture below is deliberately a small inline dict, not the real
config/location_tiers.yaml: these tests pin the *matching algorithm*, and should
not fail the day a city's weight is retuned.
"""

from __future__ import annotations

import pytest

from jobpilot.score.fit_scorer import location_match

TIERS = {
    "fallback_tier": 0.15,
    "locations": {
        "Boston": {"default": 1.0, "aliases": ["Boston", "Cambridge", "Boston, MA"]},
        "New York": {"default": 1.0, "aliases": ["New York", "NYC", "New York, NY"]},
        "Chicago": {"default": 0.9, "finance": 1.0, "ds": 1.0, "aliases": ["Chicago", "Chicago, IL"]},
        "Remote": {"default": 0.9, "aliases": ["Remote", "US Remote", "Fully Remote"]},
        "Nice": {"default": 0.25, "aliases": ["Nice", "Nice, France"]},
    },
}


def job(location=None, track=None, remote=0) -> dict:
    return {"location": location, "track": track, "remote": remote}


def test_track_skew_within_one_city():
    """The whole point of the change: same city, different track, different weight."""
    assert location_match(job("Chicago, IL", track="swe"), TIERS) == 0.9
    assert location_match(job("Chicago, IL", track="finance"), TIERS) == 1.0
    assert location_match(job("Chicago, IL", track="ds"), TIERS) == 1.0


def test_track_without_an_override_falls_back_to_default():
    # 'other' is the corpus majority and has no per-track row anywhere.
    assert location_match(job("Chicago, IL", track="other"), TIERS) == 0.9
    assert location_match(job("Chicago, IL", track=None), TIERS) == 0.9
    assert location_match(job("Boston", track="finance"), TIERS) == 1.0  # no finance key


def test_alias_match():
    assert location_match(job("NYC", track="swe"), TIERS) == 1.0


def test_substring_match_on_decorated_location():
    assert location_match(job("Boston, MA (Onsite)", track="swe"), TIERS) == 1.0
    assert location_match(job("San Francisco, CA (Hybrid)", track="swe"), TIERS) == 0.15  # not in fixture


def test_case_insensitive():
    assert location_match(job("bOsToN, ma", track="swe"), TIERS) == 1.0
    assert location_match(job("  nyc  ", track="ds"), TIERS) == 1.0


def test_remote_by_location_string():
    assert location_match(job("US Remote", track="swe"), TIERS) == 0.9


def test_unknown_location_gets_fallback_not_zero():
    """A location we never listed is uncertain, not disqualifying."""
    assert location_match(job("Reykjavik, Iceland", track="swe"), TIERS) == 0.15


def test_missing_location_gets_fallback():
    assert location_match(job(None, track="swe"), TIERS) == 0.15
    assert location_match(job("", track="swe"), TIERS) == 0.15


def test_exact_match_beats_substring_from_another_city():
    """Pass 1 must win. With a substring-first pass, 'New York' could be captured
    by any alias that happens to be a substring of it."""
    tiers = {
        "fallback_tier": 0.15,
        "locations": {
            "Newark": {"default": 0.2, "aliases": ["New"]},   # adversarial: substring of "New York"
            "New York": {"default": 1.0, "aliases": ["New York", "NYC"]},
        },
    }
    assert location_match(job("New York", track="swe"), tiers) == 1.0


class TestRemoteFlag:
    """job.remote is a column of its own, and 210 remote jobs carry a city string
    that never says 'remote'. Such a job takes the better of the two tiers."""

    def test_remote_flag_with_unlisted_city_floors_at_remote_tier(self):
        assert location_match(job("Reykjavik, Iceland", track="swe", remote=1), TIERS) == 0.9

    def test_remote_flag_with_strong_city_keeps_the_city_tier(self):
        assert location_match(job("New York, NY", track="swe", remote=1), TIERS) == 1.0

    def test_remote_flag_with_weak_city_still_gets_remote_tier(self):
        assert location_match(job("Nice, France", track="swe", remote=1), TIERS) == 0.9

    def test_remote_flag_with_no_location(self):
        assert location_match(job(None, track="swe", remote=1), TIERS) == 0.9


@pytest.mark.parametrize("location,expected", [
    ("Nice", 0.25),
    ("Nice, France", 0.25),
])
def test_low_tier_city_scores_low_not_zero(location, expected):
    """Spec exit criterion: a Nice role returns 0.25, not 0.0 — it's a long shot,
    not a knockout."""
    assert location_match(job(location, track="swe"), TIERS) == expected
