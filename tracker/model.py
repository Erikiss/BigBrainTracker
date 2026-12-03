"""Shared data model."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from .names import title_key


@dataclass
class Publication:
    source: str
    pid: str
    title: str
    url: str
    published: dt.date | None = None
    authors: list[str] = field(default_factory=list)
    venue: str | None = None
    categories: list[str] = field(default_factory=list)
    doi: str | None = None
    arxiv_id: str | None = None
    google_date: str | None = None
    discovered_at: str | None = None  # ISO 8601 UTC timestamp
    matched_authors: list[str] = field(default_factory=list)

    @property
    def title_id(self) -> str:
        return title_key(self.title)
