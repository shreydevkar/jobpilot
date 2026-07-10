import pytest
import yaml

from jobpilot import config, config_writer
from jobpilot.config import ConfigError

PROFILE = {
    "name": "Test Candidate",
    "email": "test@example.edu",
    "phone": "+1-555-555-0123",
    "location": "Boston, MA",
    "linkedin": "linkedin.com/in/test-candidate",
    "github": "github.com/test-candidate",
    "visa": {"status": "F-1", "requires_sponsorship": True,
             "work_auth_notes": "STEM OPT eligible"},
    "graduation": {"school": "Boston University", "date": "2026-12-15"},
    "preferred_locations": ["Boston", "Remote"],
    "exclusions": ["Senior", "Staff"],
    "referrals": [{"company": "Tesla", "contact": "Contact Name"}],
}

SOURCES = {"sources": {
    "github_repos": {"enabled": True, "repos": ["a/b"]},
    "greenhouse": {"enabled": True, "companies": ["stripe", "databricks"]},
    "workday": {"enabled": False, "companies": []},
}}

WEIGHTS = {"swe": {"skill_match": 0.35, "seniority_match": 0.20, "sponsorship_match": 0.20,
                   "location_match": 0.10, "domain_bonus": 0.15}}


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    (tmp_path / "profile.yaml").write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    (tmp_path / "sources.yaml").write_text(yaml.safe_dump(SOURCES), encoding="utf-8")
    (tmp_path / "scoring_weights.yaml").write_text(yaml.safe_dump(WEIGHTS), encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_writer, "CONFIG_DIR", tmp_path)
    return tmp_path


def read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_update_profile_writes_and_backs_up(config_dir):
    config_writer.update_profile({"name": "Test Person", "email": "new@example.edu"})
    data = read(config_dir / "profile.yaml")
    assert data["name"] == "Test Person" and data["email"] == "new@example.edu"
    assert list(config_dir.glob("profile.yaml.*.bak")), "no backup written"


def test_update_profile_preserves_unlisted_keys(config_dir):
    """Referrals and graduation aren't in the form; they must survive a save."""
    config_writer.update_profile({"name": "Test", "email": "x@example.edu"})
    data = read(config_dir / "profile.yaml")
    assert data["referrals"][0]["company"] == "Tesla"
    assert data["graduation"]["school"] == "Boston University"
    assert data["visa"]["work_auth_notes"] == "STEM OPT eligible"


def test_update_profile_ignores_unknown_keys(config_dir):
    """The settings form cannot inject arbitrary structure into profile.yaml."""
    config_writer.update_profile({"name": "Test", "email": "x@example.edu",
                                  "evil": "payload", "referrals": [{"company": "Fake"}]})
    data = read(config_dir / "profile.yaml")
    assert "evil" not in data
    assert data["referrals"][0]["company"] == "Tesla"  # not overwritten


def test_update_profile_requires_name_and_email(config_dir):
    with pytest.raises(ConfigError, match="required"):
        config_writer.update_profile({"name": "", "email": "x@example.edu"})
    with pytest.raises(ConfigError, match="required"):
        config_writer.update_profile({"name": "Test", "email": ""})


def test_update_profile_toggles_sponsorship(config_dir):
    config_writer.update_profile({"name": "S", "email": "e@x.com", "requires_sponsorship": False})
    assert read(config_dir / "profile.yaml")["visa"]["requires_sponsorship"] is False
    assert read(config_dir / "profile.yaml")["visa"]["status"] == "F-1"  # rest of visa intact


def test_update_profile_cleans_list_entries(config_dir):
    config_writer.update_profile({"name": "S", "email": "e@x.com",
                                  "preferred_locations": [" Boston ", "", "NYC"]})
    assert read(config_dir / "profile.yaml")["preferred_locations"] == ["Boston", "NYC"]


def test_update_sources_toggles_and_edits_companies(config_dir):
    config_writer.update_sources(
        enabled={"greenhouse": False, "workday": True},
        companies={"greenhouse": ["stripe", " ramp "]},
    )
    data = read(config_dir / "sources.yaml")["sources"]
    assert data["greenhouse"]["enabled"] is False
    assert data["workday"]["enabled"] is True
    assert data["greenhouse"]["companies"] == ["stripe", "ramp"]
    assert data["github_repos"]["repos"] == ["a/b"]  # untouched key survives


def test_update_sources_ignores_unknown_source(config_dir):
    config_writer.update_sources(enabled={"linkedin": True})
    assert "linkedin" not in read(config_dir / "sources.yaml")["sources"]


def test_weights_must_sum_to_one(config_dir):
    bad = {"swe": {**WEIGHTS["swe"], "skill_match": 0.90}}
    with pytest.raises(ConfigError, match="must be 1.00"):
        config_writer.update_scoring_weights(bad)
    # File unchanged.
    assert read(config_dir / "scoring_weights.yaml")["swe"]["skill_match"] == 0.35


def test_weights_accept_valid_sum(config_dir):
    good = {"swe": {"skill_match": 0.40, "seniority_match": 0.20, "sponsorship_match": 0.20,
                    "location_match": 0.10, "domain_bonus": 0.10}}
    config_writer.update_scoring_weights(good)
    assert read(config_dir / "scoring_weights.yaml")["swe"]["skill_match"] == 0.40


def test_write_is_atomic_no_tmp_left_behind(config_dir):
    config_writer.update_profile({"name": "S", "email": "e@x.com"})
    assert not list(config_dir.glob("*.tmp"))
