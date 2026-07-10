"""Ingesters registry. Each ingester pulls postings from one source into jobs.db."""

from __future__ import annotations

from jobpilot.ingest.base import Ingester, IngestResult


def get_ingesters(sources_config: dict) -> dict[str, Ingester]:
    """Build enabled ingesters from config/sources.yaml. Sources without an
    implementation yet (greenhouse, lever, ...) are simply absent."""
    from jobpilot.ingest.ashby import AshbyIngester
    from jobpilot.ingest.github_repos import GithubReposIngester
    from jobpilot.ingest.greenhouse import GreenhouseIngester
    from jobpilot.ingest.lever import LeverIngester

    available = {
        "github_repos": GithubReposIngester,
        "greenhouse": GreenhouseIngester,
        "lever": LeverIngester,
        "ashby": AshbyIngester,
    }
    ingesters: dict[str, Ingester] = {}
    for name, cls in available.items():
        cfg = sources_config.get(name, {})
        if cfg.get("enabled"):
            ingesters[name] = cls(cfg)
    return ingesters


__all__ = ["Ingester", "IngestResult", "get_ingesters"]
