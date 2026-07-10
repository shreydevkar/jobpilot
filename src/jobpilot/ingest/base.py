"""Abstract Ingester. Outbound HTTP goes through net.PoliteClient (PLAN.md §2)."""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from jobpilot.net import MIN_SECONDS_PER_DOMAIN, USER_AGENT, PoliteClient

__all__ = ["Ingester", "IngestResult", "USER_AGENT", "MIN_SECONDS_PER_DOMAIN"]


@dataclass
class IngestResult:
    source: str
    new: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


class Ingester(ABC):
    source_name: str = ""

    def __init__(self, config: dict):
        self.config = config
        self._http = PoliteClient()

    @abstractmethod
    def ingest(self, conn: sqlite3.Connection) -> IngestResult:
        """Pull postings and upsert into the DB. Must be idempotent."""

    def fetch(self, url: str) -> str:
        return self._http.get_text(url)

    def close(self) -> None:
        self._http.close()
