"""Permanent report history, Google search checkpoints and unresolved candidates."""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .identity import arxiv_id, canonical_url, identity_keys, normalize_doi
from .model import Publication


@dataclass
class _Work:
    publication: Publication
    aliases: set[str]
    reported: bool

    def to_dict(self) -> dict:
        fields = asdict(self.publication)
        if self.publication.published is not None:
            fields["published"] = self.publication.published.isoformat()
        return {"publication": fields, "aliases": sorted(self.aliases), "reported": self.reported}

    @classmethod
    def from_dict(cls, data: dict) -> "_Work":
        fields = dict(data["publication"])
        if fields.get("published"):
            fields["published"] = dt.date.fromisoformat(fields["published"])
        return cls(Publication(**fields), set(data["aliases"]), data["reported"])

    def merge(self, other: "_Work") -> None:
        self.aliases.update(other.aliases)
        self.reported |= other.reported
        pub, incoming = self.publication, other.publication
        for field in ("authors", "categories", "matched_authors"):
            setattr(pub, field, list(dict.fromkeys(getattr(pub, field) + getattr(incoming, field))))
        for field in ("published", "doi", "arxiv_id", "venue", "title"):
            if not getattr(pub, field):
                setattr(pub, field, getattr(incoming, field))
        if incoming.discovered_at and (
            not pub.discovered_at
            or dt.datetime.fromisoformat(incoming.discovered_at) < dt.datetime.fromisoformat(pub.discovered_at)
        ):
            pub.discovered_at = incoming.discovered_at
            pub.google_date = incoming.google_date or pub.google_date
        elif not pub.google_date:
            pub.google_date = incoming.google_date


class State:
    """Version 3 keeps v1/v2 entries intact and indexes new records across people/providers."""

    def __init__(self, path: str | Path, entries: dict[str, str] | None = None,
                 scan_cursors: dict[str, str] | None = None):
        self.path = Path(path)
        self.entries = dict(entries or {})
        self.scan_cursors = dict(scan_cursors or {})
        self.queries: dict[str, dict] = {}
        self.candidates: dict[str, dict] = {}
        self._works: dict[str, _Work] = {}
        self._by_alias: dict[str, str] = {}
        self._legacy_ids: set[str] = set()
        for key in self.entries:
            _, _, pid = key.partition("|")
            if pid.startswith("title:"):
                continue
            self._legacy_ids.add(pid)
            if pid.startswith("openalex:W") and pid.removeprefix("openalex:W").isdigit():
                self._legacy_ids.add("url:https://openalex.org/" + pid.removeprefix("openalex:"))
            if base_id := arxiv_id(pid):
                self._legacy_ids.add("arxiv:" + base_id)
            if doi := normalize_doi(pid):
                self._legacy_ids.add("doi:" + doi)

    @classmethod
    def load(cls, path: str | Path) -> "State":
        file_path = Path(path)
        if not file_path.exists():
            return cls(file_path)
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if data.get("version", 1) not in {1, 2, 3}:
            raise ValueError(f"Unbekannte Zustandsversion in {file_path}")
        state = cls(file_path, data.get("entries"), data.get("scan_cursors"))
        state.queries = data.get("queries", {})
        state.candidates = data.get("candidates", {})
        for key, record in data.get("works", {}).items():
            work = _Work.from_dict(record)
            state._works[key] = work
            for alias in work.aliases:
                state._by_alias[alias] = key
        return state

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 3,
            "entries": self.entries,
            "scan_cursors": self.scan_cursors,
            "works": {key: work.to_dict() for key, work in self._works.items()},
            "queries": self.queries,
            "candidates": self.candidates,
        }
        tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False)
        try:
            with tmp:
                json.dump(payload, tmp, indent=1, ensure_ascii=False, sort_keys=True)
                tmp.write("\n")
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def is_seen(self, person_name: str, publication: Publication) -> bool:
        keys = identity_keys(publication)
        return bool(self._legacy_ids.intersection(keys)
                    or any(key in self._by_alias for key in keys)
                    or f"{person_name}|title:{publication.title_id}" in self.entries)

    def record(self, publication: Publication, matched_names: Iterable[str]) -> None:
        """Union identifiers and verified matches, suppressing already reported works."""
        keys = identity_keys(publication)
        if not keys:
            raise ValueError("Publikation ohne Kennung oder kanonische URL")
        names = list(dict.fromkeys([*publication.matched_authors, *matched_names]))
        legacy = bool(self._legacy_ids.intersection(keys)) or any(
            f"{name}|title:{publication.title_id}" in self.entries for name in names
        )
        pub = replace(publication, matched_authors=names, url=canonical_url(publication.url))
        work = _Work(pub, set(keys), legacy)
        # A newly verified page can connect previously distinct DOI-only and arXiv-only records.
        record_keys = list(dict.fromkeys(self._by_alias[k] for k in keys if k in self._by_alias))
        if record_keys:
            existing = self._works.pop(record_keys[0])
            existing.merge(work)
            work = existing
            for old_key in record_keys[1:]:
                work.merge(self._works.pop(old_key))
        for kind, field in (("arxiv:", "arxiv_id"), ("doi:", "doi")):
            aliases = sorted(k for k in work.aliases if k.startswith(kind))
            setattr(work.publication, field, aliases[0][len(kind):] if aliases else None)
        key = identity_keys(work.publication)[0]
        work.publication.pid = key
        work.publication.matched_authors.sort(key=str.casefold)
        self._works[key] = work
        for alias in work.aliases:
            self._by_alias[alias] = key

    def pending_publications(self) -> list[Publication]:
        return [work.publication for work in self._works.values() if not work.reported]

    def acknowledge(self, publications: Iterable[Publication]) -> None:
        """Call after rendering the reports, so a saved page survives an interruption."""
        for pub in publications:
            for key in identity_keys(pub):
                if key in self._by_alias:
                    self._works[self._by_alias[key]].reported = True
                    break
